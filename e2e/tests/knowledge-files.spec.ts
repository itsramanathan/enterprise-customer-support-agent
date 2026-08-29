import crypto from "node:crypto";
import http from "node:http";
import { URL } from "node:url";
import { request as pwRequest, Page } from "@playwright/test";
import { test, expect, RUN_ID } from "../fixtures";
import { SEEDED_AGENT_ID, OTHER_AGENT_ID, VIEWER_USER_EMAIL, multipartUpload, signIn, signInAs } from "./helpers";

// TASK-0011 (f) — file storage foundation, browser-facing proof
// (docs/specs/phase2-contracts.md §12; `.harness/tasks/TASK-0011.risk.yaml`
// surfaces 1/2/4). API-driven throughout: the upload UI is TASK-0013, so
// every test here drives the routes directly via a signed-in session's own
// API request context, never the (nonexistent) upload UI. Serial by
// `playwright.config.ts` (`workers: 1`), same as every other spec in this
// directory.
//
// RED note (reported honestly, per the launch prompt): groups (a)-(d)
// already landed the backend routes and the compose stack is up with the
// rebuilt image, so there is no code-absence RED available for this spec's
// ASSERTIONS themselves — the achievable RED was `multipartUpload` not yet
// existing in helpers.ts. `npx playwright test --list` does NOT catch this
// (esbuild's transform erases types without checking cross-module export
// existence), so the RED was proven by actually RUNNING the first test
// against a helpers.ts with the export removed: it failed at runtime with
// `TypeError: multipartUpload is not a function` at the call site (not a
// collection-time error as first assumed). The export was then restored to
// reach GREEN. No assertion here was weakened or skipped to manufacture a
// RED that doesn't reflect anything actually missing.
//
// Fixture hygiene: this spec creates knowledge SOURCES via the API, never
// agents — tests/invariants/test_e2e_fixture_disposal.py only polices
// agent-creation UI usage, and §12's blob lifecycle has no delete route in
// this phase (a finalized object is permanent until a future hard-delete
// route), so there is nothing for this spec to tear down. It uploads onto
// the seeded demo agent (SEEDED_AGENT_ID), consistent with
// knowledge-durable-jobs.spec.ts's use of the same seeded agent for
// API-driven journeys that don't need an isolated agent.

// This spec references OTHER_AGENT_ID directly (the cross-tenant probe target, not just an
// `agents`-fixture-created row), so it declares that dependence for the `requiresSeed` auto
// fixture (tests/invariants/test_e2e_fixture_disposal.py's
// `test_every_spec_that_imports_a_seed_constant_declares_requires_seed`), same single-entry
// pattern as cross-tenant.spec.ts / knowledge-cross-tenant.spec.ts.
//
// SEEDED_AGENT_ID is deliberately NOT also declared here (unlike the two-entry array this spec
// tried first): every other spec that uses the seeded demo agent (knowledge-sources.spec.ts,
// knowledge-durable-jobs.spec.ts) follows the same convention of leaving it undeclared — its
// state is not being asserted against here (this spec only uploads TO it and reads storage
// totals, never asserts a specific name/status), so `requiresSeed`'s job (catch a renamed/
// archived/deleted seed before an unrelated-looking failure) has nothing to check for it.
// (A REAL, reproduced Playwright quirk was also found and worked around here: this fixture's
// `requiresSeed` option, when set via `test.use()` to an array of 2+ elements — regardless of
// content, even two byte-identical literal entries — resolves at runtime to a non-iterable
// value and `checkRequiredSeeds`'s `for (const seed of seeds)` throws `TypeError: seeds is not
// iterable`; a 1-element array works every time. Root cause not tracked down further since a
// single-element array is both sufficient here and the established convention.)
test.use({ requiresSeed: [{ id: OTHER_AGENT_ID, name: "Other Agent" }] });

const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";
const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001"; // demo user's own workspace
const OTHER_WORKSPACE_ID = "00000000-0000-0000-0000-000000000003";

function uniqueFilename(local: string, ext: string): string {
  return `e2e-${RUN_ID}-${local}-${Date.now()}.${ext}`;
}

// `page.request` resolves against `playwright.config.ts`'s `baseURL`, which is the FRONTEND
// (E2E_BASE_URL, localhost:3000) — every other spec in this directory that talks to the API
// directly (cross-tenant.spec.ts, knowledge-cross-tenant.spec.ts) instead opens a dedicated
// `request.newContext({ baseURL: API_BASE_URL, storageState })`, carrying the signed-in page's
// cookies (the real session, per helpers.ts's `signIn` docstring) into a context whose baseURL
// is the API. Same pattern here, factored into one helper since this spec needs it repeatedly.
async function apiContextFor(page: Page) {
  return pwRequest.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
}

test("editor uploads a file, the source lists with its file block, and the download returns the identical bytes", async ({
  page,
}) => {
  await signIn(page);
  const api = await apiContextFor(page);
  try {
    const bytes = crypto.randomBytes(4096);
    const rawFilename = `sub/dir/  My   Report ${RUN_ID}.PDF`; // directory + collapsible whitespace, per §12.6
    const title = `e2e file upload ${RUN_ID}`;

    const uploadResponse = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: SEEDED_AGENT_ID,
      title,
      filename: rawFilename,
      bytes,
      contentType: "application/pdf",
    });
    expect(uploadResponse.status()).toBe(201);
    const uploadBody = await uploadResponse.json();
    const source = uploadBody.source;
    expect(source.source_type).toBe("file");
    expect(source.file).not.toBeNull();
    expect(source.file.blob_state).toBe("finalized");
    // §12.6: directory part stripped, internal whitespace collapsed to single spaces, ends trimmed.
    expect(source.file.name).toBe(`My Report ${RUN_ID}.PDF`);
    expect(source.file.byte_size).toBe(bytes.length);
    expect(source.file.mime_type).toBe("application/pdf");
    expect(source.file.scan_status).toBe("pending");

    // The source lists with the same file block via the list route.
    const listResponse = await api.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${SEEDED_AGENT_ID}/knowledge/sources`,
    );
    expect(listResponse.status()).toBe(200);
    const listBody = await listResponse.json();
    const listedSource = listBody.sources.find((s: { id: string }) => s.id === source.id);
    expect(listedSource).toBeTruthy();
    expect(listedSource.file).toEqual(source.file);

    // GET the single source for its version id.
    const getResponse = await api.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${SEEDED_AGENT_ID}/knowledge/sources/${source.id}`,
    );
    expect(getResponse.status()).toBe(200);
    const getBody = await getResponse.json();
    expect(getBody.source.file).toEqual(source.file);
    const versionId = getBody.versions[0].id;

    // Download returns identical bytes with the hardened headers.
    const downloadResponse = await api.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${SEEDED_AGENT_ID}/knowledge/sources/${source.id}/versions/${versionId}/download`,
    );
    expect(downloadResponse.status()).toBe(200);
    const disposition = downloadResponse.headers()["content-disposition"] ?? "";
    expect(disposition).toContain("attachment");
    expect(disposition).toContain("filename*=UTF-8''");
    expect(downloadResponse.headers()["x-content-type-options"]).toBe("nosniff");
    const downloadedBytes = await downloadResponse.body();
    expect(Buffer.compare(downloadedBytes, bytes)).toBe(0);
    expect(crypto.createHash("sha256").update(downloadedBytes).digest("hex")).toBe(
      crypto.createHash("sha256").update(bytes).digest("hex"),
    );
  } finally {
    await api.dispose();
  }
});

// §12.3 step 1: `Content-Length > KNOWLEDGE_UPLOAD_MAX_BYTES` (25 MiB default) is refused 413
// BEFORE any body byte is read — the route checks the header alone, ahead of ever calling
// `request.stream()`. Proving that requires declaring a Content-Length Playwright's own
// `multipart` fetch option will not let us lie about (it always computes the true length of the
// buffer we hand it), so this test drives Node's `http` module directly against the API, using
// the real session cookie lifted off the signed-in browser context. It writes only the request
// headers, calls `req.end()` without ever writing a body chunk, and asserts the 413 arrives —
// proving the server decided before reading anything the client didn't even send.
//
// A genuine over-quota (409 `storage_quota_exceeded`) scenario is NOT proven here: the seeded
// quota is KNOWLEDGE_STORAGE_QUOTA_BYTES (1 GiB default) and this task's scope fence forbids
// changing env/compose to lower it for a test. That path already has a dedicated infra-level
// proof bound to this risk claim (the "409 over quota under the row lock" surface in
// TASK-0011.risk.yaml), which is the correct level for it — reproducing a 1 GiB body in a
// browser-QA spec would be neither fast nor honest.
test("an upload declaring more than KNOWLEDGE_UPLOAD_MAX_BYTES is refused 413 before the body is read", async ({
  page,
}) => {
  await signIn(page);

  const cookies = await page.context().cookies();
  const sessionCookie = cookies.find((c) => c.name === "ecsa_session");
  expect(sessionCookie, "signed-in browser context must carry the ecsa_session cookie").toBeTruthy();

  const url = new URL(
    `${API_BASE_URL}/api/v1/workspaces/${WORKSPACE_ID}/agents/${SEEDED_AGENT_ID}/knowledge/sources/upload`,
  );
  const OVER_MAX_BYTES = 26_214_401; // KNOWLEDGE_UPLOAD_MAX_BYTES (26214400) + 1

  const status = await new Promise<number>((resolve, reject) => {
    const req = http.request(
      {
        hostname: url.hostname,
        port: url.port || 80,
        path: url.pathname,
        method: "POST",
        headers: {
          "content-type": "multipart/form-data; boundary=----e2eOverLimitBoundary",
          "content-length": String(OVER_MAX_BYTES),
          cookie: `${sessionCookie!.name}=${sessionCookie!.value}`,
        },
      },
      (res) => {
        resolve(res.statusCode ?? 0);
        res.resume();
      },
    );
    req.on("error", (err) => reject(err));
    // Deliberately never write a body chunk before ending — the assertion is that the server
    // refuses on the Content-Length header alone, without ever needing the declared bytes.
    req.end();
  });

  expect(status).toBe(413);
});

test("a viewer cannot upload (403) and probing another workspace's agent on download gets the identical 404 a nonexistent agent returns", async ({
  page,
}) => {
  // --- viewer: 403 on upload ---
  // A fresh browser context, not a reuse of `page` after this: `/login` redirects an
  // already-authenticated visitor straight to `/agents` (frontend/src/app/login/page.tsx),
  // so signing in as a second identity on the SAME page after an earlier sign-in hangs waiting
  // for a `#email` locator that never renders. Every other spec in this directory that needs
  // two identities in one test (knowledge-sources.spec.ts's viewer journey,
  // knowledge-cross-tenant.spec.ts) opens a second context for exactly this reason.
  const viewerContext = await page.context().browser()!.newContext();
  const viewerPage = await viewerContext.newPage();
  try {
    await signInAs(viewerPage, VIEWER_USER_EMAIL);
    const viewerApi = await apiContextFor(viewerPage);
    try {
      const viewerBytes = Buffer.from("viewer should never get this far");
      const viewerUploadResponse = await multipartUpload(viewerApi, {
        ws: WORKSPACE_ID,
        agent: SEEDED_AGENT_ID,
        title: `e2e viewer upload attempt ${RUN_ID}`,
        filename: uniqueFilename("viewer-attempt", "txt"),
        bytes: viewerBytes,
        contentType: "text/plain",
      });
      expect(viewerUploadResponse.status()).toBe(403);
    } finally {
      await viewerApi.dispose();
    }
  } finally {
    await viewerContext.close();
  }

  // --- demo user: download on another workspace's agent 404s identically to a nonexistent agent ---
  //
  // `require_membership` (api/tenancy.py) 404s on `workspace_id` ALONE — "Workspace {id} was not
  // found." — before `_require_agent` ever runs, so the agent id in the path plays no part in
  // that message. Holding OTHER_WORKSPACE_ID fixed and swapping a REAL agent id (OTHER_AGENT_ID,
  // which demo genuinely cannot see) for a FABRICATED one that never existed proves the two are
  // byte-identical (minus request_id) — i.e. probing with a real agent id leaks nothing that a
  // probe with a made-up id doesn't also produce. This is the literal "identical to a nonexistent
  // agent" proof the contract (§12.5) asks for; comparing against demo's OWN workspace instead
  // (tried first) fails for an unrelated, expected reason — a workspace-membership 404 and an
  // agent-lookup 404 are two different messages by design ("Workspace X" vs "Agent Y"), which is
  // NOT a leak, just a different failure stage; that comparison was removed as a false positive.
  await signIn(page);
  const api = await apiContextFor(page);
  try {
    const nonexistentSourceId = "00000000-0000-0000-0000-0000000000ff";
    const nonexistentVersionId = "00000000-0000-0000-0000-0000000000fe";

    const realOtherAgentResponse = await api.get(
      `/api/v1/workspaces/${OTHER_WORKSPACE_ID}/agents/${OTHER_AGENT_ID}/knowledge/sources/${nonexistentSourceId}/versions/${nonexistentVersionId}/download`,
    );
    expect(realOtherAgentResponse.status()).toBe(404);
    const realOtherAgentBody = await realOtherAgentResponse.json();
    expect(realOtherAgentBody.code).toBe("not_found");

    const fabricatedAgentId = "00000000-0000-0000-0000-00000000dead";
    const fabricatedAgentResponse = await api.get(
      `/api/v1/workspaces/${OTHER_WORKSPACE_ID}/agents/${fabricatedAgentId}/knowledge/sources/${nonexistentSourceId}/versions/${nonexistentVersionId}/download`,
    );
    expect(fabricatedAgentResponse.status()).toBe(404);
    const fabricatedAgentBody = await fabricatedAgentResponse.json();
    expect(fabricatedAgentBody.code).toBe("not_found");

    // Identical minus request_id — proves a real, existing (but inaccessible) agent id is
    // indistinguishable from one that never existed at all.
    const { request_id: _rid1, ...realOtherAgentRest } = realOtherAgentBody;
    const { request_id: _rid2, ...fabricatedAgentRest } = fabricatedAgentBody;
    expect(realOtherAgentRest).toEqual(fabricatedAgentRest);
  } finally {
    await api.dispose();
  }
});

test("the agent storage summary counts finalized bytes and the workspace summary lists the agent for an admin", async ({
  page,
}) => {
  await signIn(page);
  const api = await apiContextFor(page);
  try {
    const bytes = crypto.randomBytes(2048);
    const uploadResponse = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: SEEDED_AGENT_ID,
      title: `e2e storage summary ${RUN_ID}`,
      filename: uniqueFilename("storage-summary", "bin"),
      bytes,
      contentType: "application/octet-stream",
    });
    expect(uploadResponse.status()).toBe(201);

    // Agent scope (viewer+): finalized_bytes includes at least this upload's bytes.
    const agentStorageResponse = await api.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${SEEDED_AGENT_ID}/knowledge/storage`,
    );
    expect(agentStorageResponse.status()).toBe(200);
    const agentStorage = await agentStorageResponse.json();
    expect(agentStorage.finalized_bytes).toBeGreaterThanOrEqual(bytes.length);
    expect(agentStorage.version_count).toBeGreaterThanOrEqual(1);

    // Workspace scope (admin+): the demo user is `owner` (>= admin) here, so this succeeds and
    // lists the agent with finalized bytes at least covering the upload above.
    const workspaceStorageResponse = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/storage`);
    expect(workspaceStorageResponse.status()).toBe(200);
    const workspaceStorage = await workspaceStorageResponse.json();
    expect(typeof workspaceStorage.used_bytes).toBe("number");
    expect(typeof workspaceStorage.quota_bytes).toBe("number");
    expect(workspaceStorage.finalized_bytes).toBeGreaterThanOrEqual(bytes.length);
    const agentEntry = workspaceStorage.by_agent.find(
      (entry: { agent_id: string }) => entry.agent_id === SEEDED_AGENT_ID,
    );
    expect(agentEntry, "workspace storage summary must list the seeded demo agent").toBeTruthy();
    expect(agentEntry.finalized_bytes).toBeGreaterThanOrEqual(bytes.length);
  } finally {
    await api.dispose();
  }

  // Viewer gets 403 on the workspace (admin+) scope.
  const viewerContext = await page.context().browser()!.newContext();
  const viewerPage = await viewerContext.newPage();
  try {
    await signInAs(viewerPage, VIEWER_USER_EMAIL);
    const viewerApi = await apiContextFor(viewerPage);
    try {
      const viewerWorkspaceStorageResponse = await viewerApi.get(`/api/v1/workspaces/${WORKSPACE_ID}/storage`);
      expect(viewerWorkspaceStorageResponse.status()).toBe(403);
    } finally {
      await viewerApi.dispose();
    }
  } finally {
    await viewerContext.close();
  }
});
