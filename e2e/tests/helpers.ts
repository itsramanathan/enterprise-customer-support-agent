import { execFileSync } from "node:child_process";
import path from "node:path";
import { APIRequestContext, APIResponse, Page, expect } from "@playwright/test";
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

// TASK-0010 group (f) — durable-jobs e2e. This file lives at e2e/tests/helpers.ts; gate.py's
// run_browser_qa launches Playwright with cwd=e2e (tools/harness/gate.py `run_browser_qa`), so
// `process.cwd()` inside a spec resolves to e2e/, NOT the repo root docker-compose.yml lives in.
// `__dirname` is stable regardless of which process launched the test, so the repo root is
// always two levels up from this file (e2e/tests/../..).
const REPO_ROOT = path.resolve(__dirname, "..", "..");

const API_HEALTH_URL = `${process.env.E2E_API_BASE_URL ?? "http://localhost:8000"}/health`;

/**
 * Runs `docker compose <args>` against this repo's compose file, from the repo root resolved
 * via `__dirname` (see REPO_ROOT above) rather than the current process's cwd. Synchronous and
 * blocking on purpose for `restart app`: the durable-jobs spec needs the API process to actually
 * be down before it starts polling `/health`, and a fire-and-forget `exec` would race that.
 */
export function runCompose(args: string[]): string {
  return execFileSync("docker", ["compose", ...args], {
    cwd: REPO_ROOT,
    encoding: "utf-8",
    stdio: ["ignore", "pipe", "pipe"],
  });
}

/**
 * Polls GET /health until it returns 200, or the timeout elapses. Used after
 * `docker compose restart app` — during the restart window `fetch` throws (ECONNREFUSED / the
 * old connection resetting), and `expect.poll`'s callback treats a THROW as an immediate
 * failure rather than a retry, so every attempt is wrapped in try/catch and reduced to a status
 * code (0 standing in for "unreachable") for `expect.poll` to keep retrying against.
 */
// TASK-0011 (f), §12.3: a shared multipart-upload builder for
// knowledge-files.spec.ts's POST (new file source) and PUT (new version of
// an existing file source) upload routes. Uses Playwright's own `multipart`
// fetch option rather than hand-building a multipart body — Playwright
// computes a correct `Content-Length` for the actual bytes sent, which is
// exactly what the "happy path" upload proof (identical bytes round-trip)
// needs; the 413-pre-read proof needs a Content-Length that does NOT match
// reality and is deliberately NOT built through this helper (it drives
// Node's `http` module directly — see knowledge-files.spec.ts).
export interface MultipartUploadOptions {
  ws: string;
  agent: string;
  title?: string;
  reason?: string;
  filename: string;
  bytes: Buffer;
  contentType: string;
  /** When set, PUTs a new version onto this existing file source instead of POSTing a new one. */
  sourceId?: string;
}

export function multipartUpload(
  request: APIRequestContext,
  opts: MultipartUploadOptions,
): Promise<APIResponse> {
  const base = `/api/v1/workspaces/${opts.ws}/agents/${opts.agent}/knowledge/sources`;
  const multipart: Record<string, string | { name: string; mimeType: string; buffer: Buffer }> = {
    file: { name: opts.filename, mimeType: opts.contentType, buffer: opts.bytes },
  };
  if (opts.title !== undefined) multipart.title = opts.title;
  if (opts.reason !== undefined) multipart.reason = opts.reason;

  if (opts.sourceId) {
    return request.put(`${base}/${opts.sourceId}/upload`, { multipart });
  }
  return request.post(`${base}/upload`, { multipart });
}

// CI wave 2 [CI-G] — the ONE way a spec submits a retrieval-preview query. The panel
// (RetrievalPreviewPanel.tsx) is a client component whose submit is
// `disabled={isPending || !query.trim()}`: server-rendered `<button disabled>`, cleared only once
// React has the typed text in state. A `fill` that lands before hydration (observed on the CI
// runner: harness-gate run 33979660347, knowledge-poisoned-render attempt 1 — `fill` succeeded,
// the button stayed disabled for the full 30 s test timeout) types into the server HTML and
// React never sees it. The precondition is therefore the button's OWN enabled state: fill, then
// require enabled, retrying the pair until React has the text — a pre-hydration fill is simply
// retyped. Every spec goes through here so no site can regress to the bare fill+click shape.
export async function submitRetrievalPreview(page: Page, query: string): Promise<void> {
  const input = page.getByTestId("retrieval-preview-query");
  const submit = page.getByTestId("retrieval-preview-submit");
  await expect(input).toBeVisible();
  await expect(async () => {
    await input.fill(query);
    await expect(submit).toBeEnabled({ timeout: 1_000 });
  }).toPass();
  await submit.click();
}

export async function waitForApiHealthy(timeoutMs = 45_000): Promise<void> {
  await expect
    .poll(
      async () => {
        try {
          const response = await fetch(API_HEALTH_URL);
          return response.status;
        } catch {
          return 0;
        }
      },
      { timeout: timeoutMs, message: `GET ${API_HEALTH_URL} never returned 200` },
    )
    .toBe(200);
}
