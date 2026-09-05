import { request as pwRequest, type APIRequestContext } from "@playwright/test";
import { test, expect } from "../fixtures";
import { runCompose, signIn, signInAs, VIEWER_USER_EMAIL, waitForApiHealthy } from "./helpers";
import { resolveScreenshotDir } from "./screenshot-dir";

// TASK-0010 group (f) — headed e2e for the durable ingestion-job-lease surface
// (.harness/tasks/TASK-0010.risk.yaml, surface `ingestion-job-lease`, the three `kind: e2e`
// evidence rows). Groups (a)-(e) landed the durable pipeline itself: `POST .../train` only
// enqueues (docs/specs/phase2-contracts.md §11), a separate compose `worker` service claims/
// heartbeats/runs jobs under a lease, and `superseded` widens the terminal set the card renders
// distinctly (frontend/src/lib/knowledge-source-display.ts's JOB_TERMINAL_STATUSES /
// JOB_STATUS_DISPLAY). These three tests prove: (1) a job survives an API-process restart and
// the role-variant (viewer-denied) shape around it, (2) a worker-executed transport failure
// surfaces in the UI exactly as the old inline-runner failure did, and (3) Train is
// keyboard-reachable and a superseded job renders terminal rather than spinning forever.
//
// docker compose lifecycle rules (per the launch prompt): NEVER `down -v`; `stop worker` is
// forbidden — the claim is that the JOB survives an API restart, not that a stopped worker is
// tolerated; `pause`/`unpause worker` is allowed for the supersession half of test 3 only,
// always undone in a `finally`; `restart app` is allowed and required for test 1. The stack
// (app, worker, scheduler, frontend, postgres, redis) must be left exactly as this suite found
// it — every helper here that changes compose state undoes it before the test ends.

const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";
const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";
// Screenshot routing: E2E_SCREENSHOT_DIR_DURABLE_JOBS, then E2E_SCREENSHOT_DIR, then os.tmpdir()
// (see ./screenshot-dir.ts; tests/invariants/test_e2e_screenshot_dir_outside_repo.py).
const SCREENSHOT_DIR = resolveScreenshotDir("knowledge-durable-jobs", "E2E_SCREENSHOT_DIR_DURABLE_JOBS");

interface JobBody {
  id: string;
  status: string;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

// Resolves a source's real id via the list API — never scraped from a DOM data attribute —
// mirroring knowledge-activation.spec.ts's established pattern for reaching the raw-API seams
// this suite needs but the UI deliberately never exposes.
async function findSourceIdByTitle(api: APIRequestContext, agentId: string, title: string): Promise<string> {
  const list = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources`);
  expect(list.ok()).toBeTruthy();
  const body = (await list.json()) as { sources: Array<{ id: string; title: string }> };
  const match = body.sources.find((s) => s.title === title);
  expect(match, `source "${title}" must be findable via the sources list API`).toBeTruthy();
  return match!.id;
}

// Polls GET /jobs/{id} until it reaches `expected`, mirroring the UI card's own poll-to-terminal
// contract (SourceCard.tsx) and knowledge-activation.spec.ts's established pattern — every
// assertion on the returned job body happens against server state, never a fixed sleep.
async function pollJobToTerminal(
  api: APIRequestContext,
  agentId: string,
  jobId: string,
  expected: string,
  timeout = 30_000,
): Promise<JobBody> {
  let job!: JobBody;
  await expect
    .poll(
      async () => {
        const resp = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/jobs/${jobId}`);
        expect(resp.ok()).toBeTruthy();
        job = ((await resp.json()) as { job: JobBody }).job;
        return job.status;
      },
      { timeout },
    )
    .toBe(expected);
  return job;
}

test("api-restart || running job: a builder's train survives `docker compose restart app`; a viewer sees no Train button and a direct POST is 403", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA durable jobs restart");

  await page.goto(`${href}/build/data-sources`);
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Restart survival policy");
  await page
    .getByTestId("source-form-content")
    .fill("This source proves a job survives an API restart. ".repeat(5));
  await page.getByTestId("source-form-submit").click();
  await expect(page.getByTestId("source-row")).toBeVisible();
  await page.screenshot({ path: `${SCREENSHOT_DIR}/01-pre-restart-staged.png` });
  // reasoning: the source exists and is staged, before any train is enqueued or the API
  // process is touched — the baseline state the restart must not disturb.

  let job!: JobBody;
  const preRestartApi = await pwRequest.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
  try {
    const sourceId = await findSourceIdByTitle(preRestartApi, agentId, "Restart survival policy");

    const enqueued = await preRestartApi.post(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${sourceId}/train`,
      { data: {} },
    );
    expect(enqueued.status()).toBe(202);
    job = ((await enqueued.json()) as { job: JobBody }).job;
    expect(job.status).toBe("queued");

    // Existence check, not the interleaving check (that's the started_at-vs-restartAt
    // comparison below): proves the row was actually committed and readable through the
    // STILL-PRE-RESTART api process, before this test does anything to the API at all —
    // otherwise a later 404 post-restart could just as easily mean "the row never existed"
    // as "the row didn't survive the process boundary".
    const preRestartRead = await preRestartApi.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/jobs/${job.id}`,
    );
    expect(preRestartRead.status(), "the job row must exist (never 404) before the restart").toBe(200);
  } finally {
    // The old context's keep-alive sockets belong to the `app` process this test is about to
    // kill; dropping it here (rather than reusing it after the restart) avoids a stale-socket
    // ECONNRESET on the first post-restart request masquerading as a product failure.
    await preRestartApi.dispose();
  }

  // execFileSync blocks until the command returns, so this genuinely happens "between the
  // click and the worker's claim" rather than racing it asynchronously — and immediately after
  // the POST above resolved, to keep the enqueue-to-restart window as tight as possible.
  const restartAt = Date.now();
  runCompose(["restart", "app"]);
  await waitForApiHealthy();

  const postRestartApi = await pwRequest.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
  try {
    // "the job row existed before the restart" — the GET closest to the restart that can still
    // be trusted is the FIRST one the freshly-healthy API answers: a 404 here would mean the row
    // never survived the process boundary at all.
    const immediateRead = await postRestartApi.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/jobs/${job.id}`,
    );
    expect(immediateRead.status(), "the job row must exist (never 404) once the API is healthy again").toBe(
      200,
    );
    const immediateJob = ((await immediateRead.json()) as { job: JobBody }).job;

    const finalJob = await pollJobToTerminal(postRestartApi, agentId, job.id, "succeeded", 45_000);
    expect(finalJob.error).toBeNull();
    expect(finalJob.started_at, "the worker must stamp started_at when it claims the job").not.toBeNull();

    // Which interleaving actually happened: compare the worker's own started_at timestamp
    // (server clock) against the moment this test issued the restart (test-process clock) — the
    // status read immediately post-health is NOT sufficient to tell the two cases apart, since a
    // 1s-poll worker can claim and finish the job before `docker compose restart` even returns.
    const claimedAfterRestart = Date.parse(finalJob.started_at!) > restartAt;
    console.log(
      `[TASK-0010 f] job ${job.id}: status immediately after health returned was ` +
        `"${immediateJob.status}"; the worker actually claimed it ` +
        `${claimedAfterRestart ? "AFTER" : "BEFORE"} the restart ` +
        `(started_at=${finalJob.started_at}, restart issued at=${new Date(restartAt).toISOString()}) — ` +
        "both interleavings are valid proofs of the same claim (the row, not the API process, is " +
        "what the worker's claim depends on), but only this comparison actually distinguishes them.",
    );
  } finally {
    await postRestartApi.dispose();
  }

  // --- the UI, through the freshly-restarted API, reaches the same terminal state ---
  await page.goto(`${href}/build/data-sources`);
  const row = page.getByTestId("source-row").first();
  await expect(row.getByTestId("source-job-status")).toHaveText(/Job: succeeded/, { timeout: 45_000 });
  await expect(row.getByTestId("source-active-version")).toContainText("v1");
  await page.screenshot({ path: `${SCREENSHOT_DIR}/02-post-restart-succeeded.png` });
  // reasoning: the card's own poll, driven entirely by the RESTARTED api process, reaches
  // succeeded — proving the job's state lived in Postgres and the worker throughout, never in
  // the API process this test just killed and revived.

  await page.getByTestId("retrieval-preview-query").fill("restart");
  await page.getByTestId("retrieval-preview-submit").click();
  const result = page.getByTestId("retrieval-preview-result").first();
  await expect(result).toContainText("Restart survival policy");
  await expect(result).toContainText("v1");

  // --- role-variant half: a viewer sees no Train button, and a direct POST is refused 403 ---
  const viewerContext = await page.context().browser()!.newContext();
  const viewerPage = await viewerContext.newPage();
  try {
    await signInAs(viewerPage, VIEWER_USER_EMAIL);
    await viewerPage.goto(`${href}/build/data-sources`);
    await expect(viewerPage.getByTestId("source-row")).toBeVisible();
    await expect(viewerPage.getByTestId("source-train-button")).toHaveCount(0);

    const viewerApi = await pwRequest.newContext({
      baseURL: API_BASE_URL,
      storageState: await viewerContext.storageState(),
    });
    try {
      const sourceId = await findSourceIdByTitle(viewerApi, agentId, "Restart survival policy");
      const denied = await viewerApi.post(
        `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${sourceId}/train`,
        { data: {} },
      );
      expect(denied.status()).toBe(403);
    } finally {
      await viewerApi.dispose();
    }
  } finally {
    await viewerContext.close();
  }
});

test("a transport failure injected mid-train, executed by the worker, surfaces as a failed job with a visible error; the previous version keeps serving", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA durable jobs worker failure");

  await page.goto(`${href}/build/data-sources`);
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Worker failure policy");
  await page
    .getByTestId("source-form-content")
    .fill("Escalate to a human agent after two failed resolutions. ".repeat(5));
  await page.getByTestId("source-form-submit").click();

  const row = page.getByTestId("source-row").first();

  // --- first train succeeds normally through the worker: v1 active, preview returns it ---
  await row.getByTestId("source-train-button").click();
  await expect(row.getByTestId("source-job-status")).toHaveText(/Job: succeeded/, { timeout: 15_000 });
  await expect(row.getByTestId("source-active-version")).toContainText("v1");

  await page.getByTestId("retrieval-preview-query").fill("escalation");
  await page.getByTestId("retrieval-preview-submit").click();
  await expect(page.getByTestId("retrieval-preview-result")).toContainText("Worker failure policy");

  // --- edit so there's a staged v2 to attempt training (never activated by the injected failure) ---
  await row.getByTestId("source-edit-button").click();
  await page
    .getByTestId("source-form-content")
    .fill("Escalate to a human agent after ONE failed resolution. ".repeat(5));
  await page.getByTestId("source-form-submit").click();
  await expect(row.getByTestId("source-active-version")).toContainText("v1");

  const api = await pwRequest.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
  let injectedJob!: JobBody;
  try {
    const sourceId = await findSourceIdByTitle(api, agentId, "Worker failure policy");

    const injected = await api.post(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${sourceId}/train`,
      { data: { inject_failure: true } },
    );
    expect(injected.status()).toBe(202);
    const initialJob = ((await injected.json()) as { job: JobBody }).job;
    // TASK-0010: the 202 response's job must be `queued` — the WORKER, not the API process,
    // executes the injected failure. A synchronous `failed` here would mean the runner ran
    // in-request, exactly the illegal transition surface 1's risk file excludes ("queued job ->
    // executed inside the API process").
    expect(initialJob.status).toBe("queued");

    injectedJob = await pollJobToTerminal(api, agentId, initialJob.id, "failed", 20_000);
    expect(injectedJob.started_at, "the worker must stamp started_at when it claims the job").not.toBeNull();
    expect(injectedJob.finished_at, "the worker must stamp finished_at when the job reaches failed").not.toBeNull();

    // TASK-0008 (P2-037): the persisted error is a translated, closed-set sentence plus a
    // support code — never the raw internal exception text — unchanged now that the WORKER,
    // not the inline runner, produces it.
    expect(injectedJob.error).toBeTruthy();
    expect(injectedJob.error).toContain("simulated failure for testing");
    expect(injectedJob.error).toMatch(/Support code: [0-9a-f-]{8,}/);
    expect(injectedJob.error).not.toContain("KNOWLEDGE_INGESTION_FAILURE_INJECTION");
  } finally {
    await api.dispose();
  }

  // --- reload the real page: the UI must render the failed job with a visible error, and the
  // version indicator must still read v1 (the previous version, still active) ---
  await page.reload();
  const reloadedRow = page.getByTestId("source-row").first();
  await expect(reloadedRow.getByTestId("source-job-status")).toHaveText(/Job: failed/);
  await expect(reloadedRow.getByTestId("source-error")).toBeVisible();
  await expect(reloadedRow.getByTestId("source-error")).toContainText("simulated failure for testing");
  await expect(reloadedRow.getByTestId("source-error")).toContainText("Support code:");
  await expect(reloadedRow.getByTestId("source-error")).not.toContainText("KNOWLEDGE_INGESTION_FAILURE_INJECTION");
  await expect(reloadedRow.getByTestId("source-active-version")).toContainText("v1");
  await page.screenshot({ path: `${SCREENSHOT_DIR}/03-worker-failure.png` });
  // reasoning: proves the WORKER path produces the same translated failure text/support-code
  // contract the UI already relied on before TASK-0010's inline-runner-to-worker migration.

  // --- previous answers still serving: preview still returns v1's content, not v2's edit ---
  await page.getByTestId("retrieval-preview-query").fill("escalation");
  await page.getByTestId("retrieval-preview-submit").click();
  const result = page.getByTestId("retrieval-preview-result").first();
  await expect(result).toContainText("Worker failure policy");
  await expect(result).toContainText("v1");
});

test("keyboard-user: Train is reachable and activatable by keyboard alone; a superseded job renders terminal, never an endless spinner", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA durable jobs keyboard supersede");

  // --- keyboard-only: Tab to Train, Enter, observe succeeded with no mouse interaction ---
  await page.goto(`${href}/build/data-sources`);
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Keyboard trained policy");
  await page.getByTestId("source-form-content").fill("This source is trained by keyboard alone. ".repeat(5));
  await page.getByTestId("source-form-submit").click();

  const row = page.getByTestId("source-row").first();
  await expect(row).toBeVisible();

  const trainButton = row.getByTestId("source-train-button");
  // Walk forward with the keyboard, as a real keyboard user would, until focus lands on Train —
  // capped so a broken tab order fails loud instead of looping forever (same pattern as
  // knowledge-sources-visual.spec.ts's keyboard-focus test).
  let reachedTrainButton = false;
  for (let i = 0; i < 40; i++) {
    await page.keyboard.press("Tab");
    const focusedTestId = await page.evaluate(() => document.activeElement?.getAttribute("data-testid"));
    if (focusedTestId === "source-train-button") {
      reachedTrainButton = true;
      break;
    }
  }
  expect(reachedTrainButton, "source-train-button must be reachable via keyboard Tab alone").toBe(true);
  await expect(trainButton).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(row.getByTestId("source-job-status")).toHaveText(/Job: succeeded/, { timeout: 15_000 });
  await page.screenshot({ path: `${SCREENSHOT_DIR}/04-keyboard-trained.png` });
  // reasoning: Train was reached and activated with zero mouse interaction, and the worker
  // completed the job exactly as a click would have.

  // --- supersession: a queued job superseded by a newer train renders terminal, never spins ---
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Supersession target");
  await page
    .getByTestId("source-form-content")
    .fill("This source's first train is superseded by a second. ".repeat(5));
  await page.getByTestId("source-form-submit").click();

  const supersedeRow = page.getByTestId("source-row").filter({ hasText: "Supersession target" });
  await expect(supersedeRow).toBeVisible();

  runCompose(["pause", "worker"]);
  let secondJob!: JobBody;
  try {
    // The first train goes through the real UI click, so the card's OWN poll (SourceCard.tsx's
    // 1s `pollJob` interval) is the thing observing the transition to `superseded` below —
    // proving the LIVE card, not merely a page reload, never spins forever on it.
    await supersedeRow.getByTestId("source-train-button").click();
    await expect(supersedeRow.getByTestId("source-job-status")).toHaveText(/Job: queued/, { timeout: 5_000 });

    const api = await pwRequest.newContext({
      baseURL: API_BASE_URL,
      storageState: await page.context().storageState(),
    });
    try {
      const sourceId = await findSourceIdByTitle(api, agentId, "Supersession target");
      const second = await api.post(
        `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${sourceId}/train`,
        { data: {} },
      );
      expect(
        second.status(),
        "a second train while the first is still queued must supersede it (202), never conflict (409) — " +
          "409 is reserved for a train against an already-RUNNING job (risk file's illegal_transitions)",
      ).toBe(202);
      secondJob = ((await second.json()) as { job: JobBody }).job;
    } finally {
      await api.dispose();
    }

    // The card's own live poll must reach the terminal "Superseded" label — capital-S per
    // knowledge-source-display.ts's JOB_STATUS_DISPLAY — on its own, worker still paused, never
    // left showing "queued" or "running" forever.
    await expect(supersedeRow.getByTestId("source-job-status")).toHaveText(/Job: Superseded/, {
      timeout: 10_000,
    });
    await page.screenshot({ path: `${SCREENSHOT_DIR}/05-supersession-terminal.png` });
    // reasoning: proves the card's poll loop terminates on `superseded` exactly as it does on
    // succeeded/failed (isJobTerminal's JOB_TERMINAL_STATUSES), rather than treating it as an
    // unrecognized status it keeps polling forever.
  } finally {
    // Undone here, before the second job is allowed to actually run — never left paused for the
    // rest of the suite even if an assertion above throws.
    runCompose(["unpause", "worker"]);
  }

  const verifyApi = await pwRequest.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
  try {
    const finalSecondJob = await pollJobToTerminal(verifyApi, agentId, secondJob.id, "succeeded", 20_000);
    expect(finalSecondJob.error).toBeNull();
  } finally {
    await verifyApi.dispose();
  }
});
