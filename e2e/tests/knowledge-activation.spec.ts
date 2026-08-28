import { request as pwRequest } from "@playwright/test";
import { test, expect } from "../fixtures";
import { signIn } from "./helpers";

// TASK-0004 group (f), F3 — the transport-failure-injection journey
// (docs/specs/phase2-contracts.md §10 "failed-train-leaves-previous-serving via the runner
// seam"). Binds .harness/tasks/TASK-0004.risk.yaml surface 2's e2e claim ("a transport failure
// injected mid-train surfaces as a failed job with a visible error in the UI, previous answers
// still serving").
//
// The seam (routes/knowledge.py's `inject_failure` opt-in on POST .../train, wired through
// InlineIngestionRunner(fail_injected=...)) is deliberately NOT exposed as any UI affordance —
// there is no button or flag anywhere in the frontend that can send it. This spec injects the
// failure via a raw API call using the signed-in browser session's own cookie (the same
// `request.newContext({ storageState })` pattern used throughout this suite for below-UI
// shapes), then reloads the real page and asserts what a BROWSER actually renders from the
// server's post-failure state — proving the UI surfaces the failure, without the UI ever
// needing to know the seam exists.
const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";
const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";

test("a transport failure injected mid-train surfaces as a failed job with a visible error; the previous version keeps serving", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA knowledge failure injection");

  await page.goto(`${href}/build/data-sources`);
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Escalation policy");
  await page.getByTestId("source-form-content").fill("Escalate to a human agent after two failed resolutions. ".repeat(5));
  await page.getByTestId("source-form-submit").click();

  const row = page.getByTestId("source-row").first();

  // --- first train succeeds normally: v1 active, preview returns it ---
  await row.getByTestId("source-train-button").click();
  await expect(row.getByTestId("source-job-status")).toHaveText(/Job: succeeded/, { timeout: 15_000 });
  await expect(row.getByTestId("source-active-version")).toContainText("v1");

  await page.getByTestId("retrieval-preview-query").fill("escalation");
  await page.getByTestId("retrieval-preview-submit").click();
  await expect(page.getByTestId("retrieval-preview-result")).toContainText("Escalation policy");

  // --- edit so there's a staged v2 to attempt training (never activated by the injected failure) ---
  await row.getByTestId("source-edit-button").click();
  await page.getByTestId("source-form-content").fill("Escalate to a human agent after ONE failed resolution. ".repeat(5));
  await page.getByTestId("source-form-submit").click();
  await expect(row.getByTestId("source-active-version")).toContainText("v1");

  // --- resolve the real source id via the list API (never scraped from a DOM data attribute
  // that may not exist), then inject a mid-train transport failure via the raw seam ---
  const api = await pwRequest.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
  try {
    const list = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources`);
    expect(list.ok()).toBeTruthy();
    const body = (await list.json()) as { sources: Array<{ id: string; title: string }> };
    const match = body.sources.find((s) => s.title === "Escalation policy");
    expect(match, "the created source must be findable via the sources list API").toBeTruthy();
    const realSourceId = match!.id;

    const injected = await api.post(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${realSourceId}/train`,
      { data: { inject_failure: true } },
    );
    expect(injected.status()).toBe(202);
    let injectedJob = ((await injected.json()) as { job: { id: string; status: string; error: string | null } })
      .job;

    // TASK-0010: worker mode runs the injected failure asynchronously — the 202 response's job
    // is `queued`, not yet `failed` (the inline runner used to make this synchronous only by
    // coincidence). Poll the job to terminal, mirroring the UI's own poll-to-terminal contract,
    // before asserting on its outcome; every assertion below is unchanged from before.
    await expect
      .poll(
        async () => {
          const jobResp = await api.get(
            `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/jobs/${injectedJob.id}`,
          );
          expect(jobResp.ok()).toBeTruthy();
          injectedJob = ((await jobResp.json()) as { job: { id: string; status: string; error: string | null } })
            .job;
          return injectedJob.status;
        },
        { timeout: 15_000 },
      )
      .toBe("failed");

    expect(injectedJob.error).toBeTruthy();
    // TASK-0008 (P2-037): the persisted error is a translated, closed-set
    // sentence plus a support code — never the raw internal exception
    // text (the injected failure's message used to name the env var that
    // triggers it, KNOWLEDGE_INGESTION_FAILURE_INJECTION, directly).
    expect(injectedJob.error).toContain("simulated failure for testing");
    expect(injectedJob.error).toMatch(/Support code: [0-9a-f-]{8,}/);
    expect(injectedJob.error).not.toContain("KNOWLEDGE_INGESTION_FAILURE_INJECTION");
  } finally {
    await api.dispose();
  }

  // --- reload the real page: the UI must render the failed job with a visible error, and
  // the version indicator must still read v1 (the previous version, still active) ---
  await page.reload();
  const reloadedRow = page.getByTestId("source-row").first();
  await expect(reloadedRow.getByTestId("source-job-status")).toHaveText(/Job: failed/);
  await expect(reloadedRow.getByTestId("source-error")).toBeVisible();
  await expect(reloadedRow.getByTestId("source-error")).not.toBeEmpty();
  await expect(reloadedRow.getByTestId("source-error")).toContainText("simulated failure for testing");
  await expect(reloadedRow.getByTestId("source-error")).toContainText("Support code:");
  await expect(reloadedRow.getByTestId("source-error")).not.toContainText("KNOWLEDGE_INGESTION_FAILURE_INJECTION");
  await expect(reloadedRow.getByTestId("source-active-version")).toContainText("v1");

  // --- previous answers still serving: preview still returns v1's content, not v2's edit ---
  await page.getByTestId("retrieval-preview-query").fill("escalation");
  await page.getByTestId("retrieval-preview-submit").click();
  const result = page.getByTestId("retrieval-preview-result").first();
  await expect(result).toContainText("Escalation policy");
  await expect(result).toContainText("v1");
});
