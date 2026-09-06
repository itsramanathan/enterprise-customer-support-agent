import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { Page } from "@playwright/test";
import { test as base, expect, RUN_ID } from "../fixtures";
import { OTHER_AGENT_ID, VIEWER_USER_EMAIL, multipartUpload, signIn, signInAs } from "./helpers";
import { resolveScreenshotDir } from "./screenshot-dir";
import {
  apiContextFor,
  trainSource,
  waitForJob,
} from "./knowledge-files-steps";

// TASK-0013.5 — headed Playwright proofs for the file product journey (§17). Every assertion
// lives in this module; `knowledge-file-journey.spec.ts` and
// `knowledge-file-journey-a11y.spec.ts` stay thin wrappers that call these functions, following
// the `knowledge-files-steps.ts` / `knowledge-files-proofs.spec.ts` precedent.
//
// Every test creates its OWN fresh agent via the `agents` fixture (never the seeded demo
// agent, never a hand-rolled create) — EXP-0009 (own and dispose every fixture) and the brief's
// explicit instruction. `agents.create(...)` is threaded through every exported function below
// via the `AgentOwner` type imported from "../fixtures" indirectly (the fixture object itself).

export const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";
export const OTHER_WORKSPACE_ID = "00000000-0000-0000-0000-000000000003";

export const DESKTOP = { width: 1280, height: 900 };
export const NARROW = { width: 390, height: 844 };

// Screenshots resolve through the shared helper (./screenshot-dir.ts): E2E_SCREENSHOT_DIR
// when the gate's environment / .env sets it, otherwise os.tmpdir() — OUTSIDE the repository
// on every platform, so a headed run never dirties the tree the harness reports `tree_clean`
// for. Enforced by tests/invariants/test_e2e_screenshot_dir_outside_repo.py.
export const SCREENSHOT_DIR = resolveScreenshotDir("knowledge-file-journey");

function shot(name: string): string {
  return path.join(SCREENSHOT_DIR, name);
}

export async function noHorizontalScroll(page: Page): Promise<void> {
  const overflow = await page.evaluate(() => {
    const doc = document.documentElement;
    return { scrollWidth: doc.scrollWidth, clientWidth: doc.clientWidth };
  });
  expect(
    overflow.scrollWidth,
    "page must not scroll horizontally at this viewport",
  ).toBeLessThanOrEqual(overflow.clientWidth + 1);
}

const FIXTURES_DIR = path.resolve(__dirname, "..", "..", "tests", "fixtures", "files");

export function fixturePath(name: string): string {
  return path.join(FIXTURES_DIR, name);
}

function uniqueLocal(local: string): string {
  return `${local}-${RUN_ID}-${Date.now()}`;
}

/**
 * Simulates a real browser drag-and-drop of a local file onto the upload dropzone
 * (`data-testid="upload-dropzone"`) by constructing an in-page `DataTransfer` carrying a real
 * `File` (bytes read from disk, base64-encoded across the Node/browser boundary since
 * `evaluateHandle` args must be JSON-serialisable). `dragover` first (so the
 * `upload-control--dragover` visual can be screenshotted), then `drop`, mirroring
 * `UploadControl.tsx`'s own `onDragOver`/`onDrop` handlers — both flow into the same
 * `stageFile` path a picker selection would, per that component's own doc comment.
 */
export async function dragDropFile(
  page: Page,
  dropzoneTestId: string,
  filePath: string,
  mimeType: string,
): Promise<void> {
  const bytes = fs.readFileSync(filePath);
  const base64 = bytes.toString("base64");
  const name = path.basename(filePath);

  const dataTransfer = await page.evaluateHandle(
    ({ base64, name, mimeType }: { base64: string; name: string; mimeType: string }) => {
      const binary = atob(base64);
      const array = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) {
        array[i] = binary.charCodeAt(i);
      }
      const file = new File([array], name, { type: mimeType });
      const dt = new DataTransfer();
      dt.items.add(file);
      return dt;
    },
    { base64, name, mimeType },
  );

  const dropzone = page.getByTestId(dropzoneTestId);
  await dropzone.dispatchEvent("dragover", { dataTransfer });
  await dropzone.dispatchEvent("drop", { dataTransfer });
}

// ---------------------------------------------------------------------------------------------
// journey.spec.ts steps
// ---------------------------------------------------------------------------------------------

export interface AgentOwner {
  create(local: string): Promise<{ id: string; href: string }>;
}

export async function uploadViaDragAndDropShowsRow(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { href } = await agents.create("QA file journey dragdrop");

  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);
  await expect(page.getByTestId("sources-empty-state")).toBeVisible();
  await noHorizontalScroll(page);
  await page.screenshot({ path: shot("01-files-empty-1280.png") });

  await page.setViewportSize(NARROW);
  await noHorizontalScroll(page);
  await page.screenshot({ path: shot("01-files-empty-390.png") });
  await page.setViewportSize(DESKTOP);

  const src = fixturePath("plain.txt");
  const bytes = fs.readFileSync(src);

  const dropzone = page.getByTestId("upload-dropzone");
  const bytesBase64 = bytes.toString("base64");
  const dataTransfer = await page.evaluateHandle(
    ({ base64, name, mimeType }: { base64: string; name: string; mimeType: string }) => {
      const binary = atob(base64);
      const array = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) array[i] = binary.charCodeAt(i);
      const file = new File([array], name, { type: mimeType });
      const dt = new DataTransfer();
      dt.items.add(file);
      return dt;
    },
    { base64: bytesBase64, name: `journey-${uniqueLocal("drop")}.txt`, mimeType: "text/plain" },
  );
  await dropzone.dispatchEvent("dragover", { dataTransfer });
  await expect(dropzone).toHaveClass(/upload-control--dragover/);
  await page.screenshot({ path: shot("02-upload-dragover-1280.png") });
  await page.setViewportSize(NARROW);
  await noHorizontalScroll(page);
  await page.screenshot({ path: shot("02-upload-dragover-390.png") });
  await page.setViewportSize(DESKTOP);

  await dropzone.dispatchEvent("drop", { dataTransfer });

  const titleInput = page.getByTestId("upload-title");
  await expect(titleInput).toBeVisible();
  const title = `e2e journey dragdrop ${RUN_ID}`;
  await titleInput.fill(title);
  await page.getByTestId("upload-submit").click();
  await expect(page.getByTestId("upload-status")).toHaveText(/^Uploaded ".*"\.$/, { timeout: 15_000 });

  const row = page.getByTestId("file-row").first();
  await expect(row).toBeVisible();
  await expect(row.getByTestId("file-row-meta")).toContainText("text/plain");
  await expect(row.getByTestId("file-row-meta")).toContainText(formatBytesLike(bytes.length));
  await expect(row.getByTestId("file-row-scan-badge")).toHaveText(/Pending|Clean|Skipped|Flagged/);
  await noHorizontalScroll(page);
  await page.screenshot({ path: shot("03-file-row-scan-badge-1280.png") });
  await page.setViewportSize(NARROW);
  await noHorizontalScroll(page);
  await page.screenshot({ path: shot("03-file-row-scan-badge-390.png") });
  await page.setViewportSize(DESKTOP);
}

// Mirrors formatBytes' "0.0 KB"-ish rendering closely enough for a `toContainText` substring
// check without importing the frontend module into this Node-side test file (a fresh
// `fs`/`node:crypto` module tree, not a shared bundler) — we only need the numeral to appear
// somewhere in the meta line, so a loose byte-count string derived independently is enough to
// prove real metadata rendered, not a placeholder.
function formatBytesLike(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)}`;
}

export async function latestVsActivePreviewNeverSwapped(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA latest active preview");
  const api = await apiContextFor(page);
  try {
    const v1Bytes = Buffer.from(`v1 content ${RUN_ID} ${crypto.randomBytes(8).toString("hex")}`);
    const uploadResp = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e latest-active ${RUN_ID}`,
      filename: uniqueLocal("v1") + ".txt",
      bytes: v1Bytes,
      contentType: "text/plain",
    });
    expect(uploadResp.status()).toBe(201);
    const sourceId: string = (await uploadResp.json()).source.id;

    const trainResp = await trainSource(api, WORKSPACE_ID, agentId, sourceId);
    expect(trainResp.status()).toBe(202);
    const job = (await trainResp.json()).job;
    const finished = await waitForJob(api, WORKSPACE_ID, agentId, job.id);
    expect(finished.status).toBe("succeeded");

    const v2Bytes = Buffer.from(`v2 content ${RUN_ID} ${crypto.randomBytes(8).toString("hex")}`);
    const v2Resp = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      filename: uniqueLocal("v2") + ".txt",
      bytes: v2Bytes,
      contentType: "text/plain",
      sourceId,
    });
    // PUT .../sources/{id}/upload (a new version onto an existing source) has no explicit
    // `status_code=` on its route decorator, so FastAPI's default 200 applies — unlike the
    // POST route (a new source), which is explicitly `status_code=201`.
    expect(v2Resp.status()).toBe(200);

    const getResp = await api.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${sourceId}`,
    );
    const getBody = await getResp.json();
    const activeVersionNumber: number = getBody.source.active_version.version;
    const latestVersionNumber: number = getBody.source.latest_version.version;
    expect(activeVersionNumber, "active version must be the lower (earlier) version number").toBeLessThan(
      latestVersionNumber,
    );

    await page.setViewportSize(DESKTOP);
    await page.goto(`${href}/build/data-sources`);

    const latestToggle = page.getByTestId("version-preview-toggle-latest");
    const activeToggle = page.getByTestId("version-preview-toggle-active");
    await expect(latestToggle).toHaveText("Latest (not yet live)");
    await expect(activeToggle).toHaveText("Active (what the agent uses)");

    // §17.1 (api/routes/knowledge.py `preview_source_version`): `text` comes from the DB
    // column populated only once THAT version has been parsed by the ingestion (train)
    // pipeline — a version that is only uploaded, never trained, legitimately previews as ""
    // (VersionPreview.tsx renders that as "Not parsed yet."), not an error and not a fallback
    // to another row's text. v2 here is staged (uploaded, not trained), so its real, honest
    // preview IS "Not parsed yet." — training it would activate it and defeat the very
    // latest-vs-active distinction this test proves. The active panel (v1, which WAS trained)
    // must show its real parsed content instead.
    await activeToggle.click();
    const activeText = page.getByTestId("version-preview-text-active");
    await expect(activeText).toContainText("v1 content");

    await latestToggle.click();
    const latestText = page.getByTestId("version-preview-text-latest");
    await expect(latestText).toHaveText("Not parsed yet.");

    const latestBody = await latestText.innerText();
    const activeBody = await activeText.innerText();
    expect(
      latestBody,
      "Latest and Active previews must render different text — a UI that ignores `which` " +
        "passes neither",
    ).not.toBe(activeBody);
    // And the reverse must never happen either: Active must never show the unparsed
    // placeholder while a real active version's parsed text exists.
    expect(activeBody).not.toBe("Not parsed yet.");

    await noHorizontalScroll(page);
    await page.screenshot({ path: shot("04-preview-latest-vs-active-1280.png") });
  } finally {
    await api.dispose();
  }
}

export async function filtersNarrowTheList(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA filters");
  const api = await apiContextFor(page);
  let sourceId = "";
  try {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${href}/build/data-sources`);
    // See uploadReachableByTabActivatesWithEnter's comment: wait for hydration before the
    // first click, or the SSR-rendered button can eat the click before React attaches its
    // handler.
    const addSourceToggle = page.getByTestId("add-source-toggle");
    await expect(addSourceToggle).toBeVisible();
    await addSourceToggle.click();
    await page.getByTestId("source-form-title").fill(`e2e filter text source ${RUN_ID}`);
    await page.getByTestId("source-form-content").fill("Text source content for the filter test. ".repeat(5));
    await page.getByTestId("source-form-submit").click();
    await expect(page.getByTestId("source-row")).toHaveCount(1, { timeout: 10_000 });

    const bytes = Buffer.from(`filter file content ${RUN_ID}`);
    const uploadResp = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e filter file source ${RUN_ID}`,
      filename: uniqueLocal("filter") + ".txt",
      bytes,
      contentType: "text/plain",
    });
    expect(uploadResp.status()).toBe(201);
    sourceId = (await uploadResp.json()).source.id;

    // The malware scan only runs as part of the ingestion (train) pipeline
    // (adapters/knowledge/ingestion_runner.py), never on plain upload — a source that is only
    // uploaded, never trained, stays scan_status="pending" indefinitely. Train it so the scan
    // filter has a real, non-"pending" status to filter on.
    const trainResp = await trainSource(api, WORKSPACE_ID, agentId, sourceId);
    expect(trainResp.status()).toBe(202);
    const job = (await trainResp.json()).job;
    await waitForJob(api, WORKSPACE_ID, agentId, job.id);

    await page.reload();
    await expect(page.getByTestId("source-row")).toHaveCount(2);

    await page.getByTestId("source-filter-type").selectOption("file");
    await expect(page.getByTestId("source-row")).toHaveCount(1);
    await expect(page.getByTestId("file-row")).toBeVisible();
    await expect(page.getByTestId("source-filter-scan")).toBeVisible();

    const getResp = await api.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${sourceId}`,
    );
    const scanStatus: string = (await getResp.json()).source.file.scan_status;
    expect(scanStatus, "training must resolve the scan status away from pending").not.toBe("pending");
    await page.reload();
    await page.getByTestId("source-filter-type").selectOption("file");

    await page.getByTestId("source-filter-scan").selectOption(scanStatus);
    await expect(page.getByTestId("source-row")).toHaveCount(1);

    const otherStatus = scanStatus === "flagged" ? "clean" : "flagged";
    await page.getByTestId("source-filter-scan").selectOption(otherStatus);
    await expect(page.getByTestId("sources-filtered-empty-state")).toBeVisible();
    await expect(page.getByTestId("source-row")).toHaveCount(0);

    await noHorizontalScroll(page);
    await page.screenshot({ path: shot("05-filters-applied-1280.png") });
  } finally {
    await api.dispose();
  }
}

export async function downloadReturnsIdenticalBytes(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA download link");
  const api = await apiContextFor(page);
  try {
    const bytes = crypto.randomBytes(2048);
    const filename = uniqueLocal("download") + ".bin";
    const uploadResp = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e download link ${RUN_ID}`,
      filename,
      bytes,
      contentType: "application/octet-stream",
    });
    expect(uploadResp.status()).toBe(201);

    await page.setViewportSize(DESKTOP);
    await page.goto(`${href}/build/data-sources`);
    const row = page.getByTestId("file-row").first();
    await expect(row).toBeVisible();

    const link = row.getByTestId("version-download-link");
    await expect(link).toBeVisible();
    const href2 = await link.getAttribute("href");
    expect(href2).toBeTruthy();
    expect(href2).toMatch(/^\/api\/knowledge\/download\?/);

    const downloadResp = await page.request.get(href2!);
    expect(downloadResp.status()).toBe(200);
    const disposition = downloadResp.headers()["content-disposition"] ?? "";
    expect(disposition).toContain("attachment");
    // §12.6: filename is collapsed/normalised server-side; the encoded stored name must
    // round-trip through the relay verbatim (same bytes the backend echoed, not re-derived
    // here).
    expect(disposition).toContain("filename*=UTF-8''");

    const downloadedBytes = await downloadResp.body();
    expect(Buffer.compare(downloadedBytes, bytes)).toBe(0);
    expect(crypto.createHash("sha256").update(downloadedBytes).digest("hex")).toBe(
      crypto.createHash("sha256").update(bytes).digest("hex"),
    );
  } finally {
    await api.dispose();
  }
}

export async function storageBarAndSettingsStorageReachable(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA storage bar settings");
  const api = await apiContextFor(page);
  try {
    const bytes = crypto.randomBytes(4096);
    const uploadResp = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e storage bar ${RUN_ID}`,
      filename: uniqueLocal("storage") + ".bin",
      bytes,
      contentType: "application/octet-stream",
    });
    expect(uploadResp.status()).toBe(201);

    await page.setViewportSize(DESKTOP);
    await page.goto(`${href}/build/data-sources`);
    const agentBar = page.locator(".sources-board__storage .storage-bar");
    await expect(agentBar).toBeVisible();
    await expect(agentBar).toContainText(/stored file/);
    await expect(agentBar).toContainText(/used/);
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot("06-storage-bar-1280.png") });

    await page.setViewportSize(NARROW);
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot("06-storage-bar-390.png") });
    await page.setViewportSize(DESKTOP);

    // Settings > Storage is reachable from the tab strip.
    await page.goto(`${href}/settings/general`);
    const storageTab = page.getByRole("tab", { name: "Storage" });
    await expect(storageTab).toBeVisible();
    await storageTab.click();
    await expect(page).toHaveURL(new RegExp(`${agentId}/settings/storage$`));

    const card = page.locator(".storage-card");
    await expect(card).toBeVisible();
    await expect(page.locator(".storage-bar__track")).toBeVisible();

    // CI wave 2 [CI-G]: the fill assertion follows the DATA, never ambient database state. An
    // unconditional `toBeVisible()` here failed on CI's fresh database (probe #2, run
    // 33979660347) and passed locally only because other tests' leftover bytes happened to
    // push a sub-pixel fill (4096 B of a 1 GiB quota = 0.00038%) over Chromium's 1/64px layout
    // unit. So: read the same workspace summary the card renders from, prove this journey's
    // own upload is in it (the journey creates the state it asserts), assert the fill's inline
    // width IS that fraction, and assert visibility conditionally — a nonzero fraction must be
    // perceptible (the component's `storage-bar__fill--nonzero` minimum width, the same
    // "<1%, never look empty" rule `formatPercent` already applies to the label), a zero one
    // must be attached at exactly 0% and hidden.
    //
    // The workspace is shared with every other spec (and, locally, with whatever else drives
    // the compose stack), so a summary read and a page render are two observations of a moving
    // figure: the pair is retried until one read and one render agree — on CI's single quiet
    // worker that is the first iteration. Chromium's CSSOM re-serialises the inline percentage
    // to 6 significant digits, hence the relative tolerance rather than exact equality.
    const fill = page.locator(".storage-bar__fill");
    let storage: { used_bytes: number; quota_bytes: number } = { used_bytes: 0, quota_bytes: 0 };
    await expect(async () => {
      const storageResp = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/storage`);
      expect(storageResp.ok(), `GET .../storage returned ${storageResp.status()}`).toBeTruthy();
      storage = await storageResp.json();
      await page.reload();
      await expect(fill).toBeAttached();
      const expectedPercent =
        (storage.quota_bytes > 0 ? Math.min(storage.used_bytes / storage.quota_bytes, 1) : 0) * 100;
      const inlineWidth = await fill.evaluate((el) => (el as HTMLElement).style.width);
      expect(inlineWidth.endsWith("%"), `fill width is not a percentage: "${inlineWidth}"`).toBe(true);
      expect(Math.abs(parseFloat(inlineWidth) - expectedPercent)).toBeLessThanOrEqual(
        Math.max(1e-12, 1e-5 * expectedPercent),
      );
    }).toPass({ timeout: 20_000 });
    // The journey created the state it asserts on: its own upload is reserved in used_bytes.
    expect(storage.used_bytes).toBeGreaterThanOrEqual(bytes.length);
    if (storage.used_bytes > 0) {
      await expect(fill).toBeVisible();
    } else {
      await expect(fill).toBeHidden();
    }
    await expect(page.locator("table")).toBeVisible();
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot("07-settings-storage-1280.png") });

    await page.setViewportSize(NARROW);
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot("07-settings-storage-390.png") });
    await page.setViewportSize(DESKTOP);

    // Viewer gets the backend's real 403 on the workspace-scope Settings > Storage page —
    // enforced server-side (INV-AUTHZ-0001), rendered through the same ErrorState as the
    // cross-tenant not-found surface.
    const viewerContext = await page.context().browser()!.newContext();
    const viewerPage = await viewerContext.newPage();
    try {
      await signInAs(viewerPage, VIEWER_USER_EMAIL);
      const response = await viewerPage.goto(`${href}/settings/storage`);
      expect(response?.ok()).toBeTruthy();
      const panel = viewerPage.locator(".state-panel--error[role='alert']");
      await expect(panel).toBeVisible();
      await expect(viewerPage.locator(".storage-card")).toHaveCount(0);
    } finally {
      await viewerContext.close();
    }
  } finally {
    await api.dispose();
  }
}

export async function dataSourcesAndSettingsStorageNoOverflow(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA no overflow");
  const api = await apiContextFor(page);
  try {
    const bytes = crypto.randomBytes(1024);
    await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e no overflow ${RUN_ID}`,
      filename: uniqueLocal("overflow") + ".bin",
      bytes,
      contentType: "application/octet-stream",
    });

    for (const viewport of [DESKTOP, NARROW]) {
      await page.setViewportSize(viewport);
      await page.goto(`${href}/build/data-sources`);
      await expect(page.getByTestId("file-row").first()).toBeVisible();
      await noHorizontalScroll(page);

      await page.goto(`${href}/settings/storage`);
      await expect(page.locator(".storage-card")).toBeVisible();
      await noHorizontalScroll(page);
    }

    // Cross-tenant: non-member navigating to another workspace's data-sources / settings
    // storage pages gets the identical not-found surface a nonexistent agent gives (§5),
    // never a 403 that would leak the agent's existence.
    await page.setViewportSize(DESKTOP);
    const response = await page.goto(`/agents/${OTHER_AGENT_ID}/build/data-sources`);
    expect(response?.ok()).toBeTruthy();
    const panel = page.locator(".state-panel--error[role='alert']");
    await expect(panel).toBeVisible();
    await expect(panel.locator(".state-panel__description")).toContainText(
      `Agent ${OTHER_AGENT_ID} was not found.`,
    );
    await expect(page.getByTestId("sources-list")).toHaveCount(0);
  } finally {
    await api.dispose();
  }
}

export async function viewerSeesRowsAndPreviewButNoMutatingControls(
  page: Page,
  agents: AgentOwner,
): Promise<void> {
  await signIn(page);
  const { href } = await agents.create("QA viewer file journey");
  const api = await apiContextFor(page);
  const agentId = href.split("/agents/")[1];
  try {
    const bytes = crypto.randomBytes(1024);
    const uploadResp = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e viewer no upload ${RUN_ID}`,
      filename: uniqueLocal("viewer") + ".txt",
      bytes,
      contentType: "text/plain",
    });
    expect(uploadResp.status()).toBe(201);

    const trainResp = await trainSource(
      api,
      WORKSPACE_ID,
      agentId,
      (await uploadResp.json()).source.id,
    );
    if (trainResp.status() === 202) {
      const job = (await trainResp.json()).job;
      await waitForJob(api, WORKSPACE_ID, agentId, job.id);
    }
  } finally {
    await api.dispose();
  }

  const viewerContext = await page.context().browser()!.newContext();
  const viewerPage = await viewerContext.newPage();
  try {
    await viewerPage.setViewportSize(DESKTOP);
    await signInAs(viewerPage, VIEWER_USER_EMAIL);
    await viewerPage.goto(`${href}/build/data-sources`);

    await expect(viewerPage.getByTestId("file-row")).toBeVisible();
    await expect(viewerPage.getByTestId("version-preview-toggle-latest")).toBeVisible();

    await expect(viewerPage.getByTestId("upload-form")).toHaveCount(0);
    await expect(viewerPage.getByTestId("upload-dropzone")).toHaveCount(0);
    await expect(viewerPage.getByTestId("version-download-link")).toHaveCount(0);
    await expect(viewerPage.getByTestId("add-source-toggle")).toHaveCount(0);

    await noHorizontalScroll(viewerPage);
    await viewerPage.screenshot({ path: shot("09-viewer-no-upload-1280.png") });
  } finally {
    await viewerContext.close();
  }
}

// ---------------------------------------------------------------------------------------------
// a11y spec steps
// ---------------------------------------------------------------------------------------------

export async function uploadReachableByTabActivatesWithEnter(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { href } = await agents.create("QA a11y keyboard upload");

  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);
  // Wait for the page to actually finish hydrating before driving keyboard Tab — without this,
  // a Tab loop that starts immediately after `goto` returns can race the client bundle's
  // hydration (observed: the assertion below saw a stale "Loading agents…" fallback, not the
  // Data sources page, because Tab presses were consumed before React attached).
  await expect(page.getByTestId("upload-dropzone")).toBeVisible();

  let reached = false;
  for (let i = 0; i < 40; i++) {
    await page.keyboard.press("Tab");
    const testId = await page.evaluate(() => document.activeElement?.getAttribute("data-testid"));
    if (testId === "upload-input") {
      reached = true;
      break;
    }
  }
  expect(reached, "the upload input must be reachable via keyboard Tab").toBe(true);

  const focusOutline = await page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    if (!el) return null;
    // Assistive-tech/sighted-keyboard-user visibility is about the FOCUSED element, and about
    // its ancestor chain (a `:focus-within` ring on the visible `.upload-control` label is an
    // equally valid design) — check both rather than assuming which one carries the ring.
    const own = getComputedStyle(el);
    const label = el.closest(".upload-control");
    const labelStyle = label ? getComputedStyle(label) : null;
    return {
      ownOutlineStyle: own.outlineStyle,
      ownOutlineWidth: own.outlineWidth,
      labelOutlineStyle: labelStyle?.outlineStyle ?? "none",
      labelOutlineWidth: labelStyle?.outlineWidth ?? "0px",
      labelBoxShadow: labelStyle?.boxShadow ?? "none",
    };
  });

  const hasVisibleRing =
    (focusOutline?.ownOutlineStyle !== "none" && focusOutline?.ownOutlineWidth !== "0px") ||
    (focusOutline?.labelOutlineStyle !== "none" && focusOutline?.labelOutlineWidth !== "0px") ||
    (focusOutline?.labelBoxShadow !== "none" && focusOutline?.labelBoxShadow !== "");

  await page.screenshot({ path: shot("08-keyboard-focus-1280.png") });

  expect(
    hasVisibleRing,
    `keyboard focus on the upload control must show a visible ring on the focused element or ` +
      `its .upload-control ancestor; observed: ${JSON.stringify(focusOutline)}`,
  ).toBe(true);

  const [chooser] = await Promise.all([
    page.waitForEvent("filechooser"),
    page.keyboard.press("Enter"),
  ]);
  await chooser.setFiles(fixturePath("plain.txt"));
  await expect(page.getByTestId("upload-status")).toContainText(/Selected/);
}

export async function everyFilterAndUploadInputHasAccessibleName(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA a11y accessible names");
  const api = await apiContextFor(page);
  try {
    await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e a11y filters ${RUN_ID}`,
      filename: uniqueLocal("a11y") + ".txt",
      bytes: Buffer.from("a11y filter fixture content"),
      contentType: "text/plain",
    });
  } finally {
    await api.dispose();
  }

  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);

  await expect(page.getByRole("combobox", { name: "Type" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Status" })).toBeVisible();

  await page.getByTestId("source-filter-type").selectOption("file");
  await expect(page.getByRole("combobox", { name: "Scan" })).toBeVisible();

  // The upload label wraps the hidden file input, so its rendered text IS the input's
  // accessible name (implicit <label> association) — `getByLabel` resolves through exactly
  // that association.
  await expect(page.getByLabel(/Drop a file here/)).toBeVisible();
}

export async function scanBadgeStatesItsStatusAsText(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA a11y scan badge text");
  const api = await apiContextFor(page);
  try {
    const uploadResp = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e a11y scan badge ${RUN_ID}`,
      filename: uniqueLocal("badge") + ".txt",
      bytes: Buffer.from("scan badge text fixture"),
      contentType: "text/plain",
    });
    expect(uploadResp.status()).toBe(201);
  } finally {
    await api.dispose();
  }

  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);

  const badge = page.getByTestId("file-row-scan-badge");
  await expect(badge).toBeVisible();
  // `textContent`, not `innerText`: the badge's CSS applies `text-transform: uppercase` for
  // visual styling, and `innerText` returns the CSS-transformed rendering ("PENDING") rather
  // than the underlying DOM text ("Pending") this check actually needs — the badge's real
  // words, not their on-screen casing, are what proves it is not colour-only.
  const text = ((await badge.textContent()) ?? "").trim();
  expect(
    ["Pending", "Clean", "Flagged", "Skipped"],
    `scan badge must render a real status word, not an empty/icon-only label (got "${text}")`,
  ).toContain(text);
}

// Deterministic, real backend refusal reachable through the actual upload UI (no
// server-config change, no impersonation): a file exactly at `DEFAULT_KNOWLEDGE_UPLOAD_MAX_BYTES`
// passes the client's `file.size > maxBytes` pre-filter (equal, not greater), but the real
// multipart request's total Content-Length (file bytes + the multipart boundary/title-field
// overhead) exceeds `KNOWLEDGE_UPLOAD_MAX_BYTES` server-side, so `_stream_upload`'s pre-read
// Content-Length check (§12.3 step 1) refuses it with a genuine 413 `upload_too_large` — the
// backend's OWN translated message, support code included, never authored on the client
// (§5 "Explicit interpretations" #4).
const UPLOAD_MAX_BYTES = 26_214_400;

export async function uploadFailureAnnouncedWithSupportCode(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { href } = await agents.create("QA a11y upload error");

  const tempPath = path.join(os.tmpdir(), `e2e-oversized-${RUN_ID}-${Date.now()}.bin`);
  const buffer = Buffer.alloc(UPLOAD_MAX_BYTES);
  fs.writeFileSync(tempPath, buffer);

  try {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${href}/build/data-sources`);
    // Wait for hydration before driving the file input: the server-rendered HTML already
    // contains the (hidden) <input type=file>, so a `setInputFiles` fired before React attaches
    // its `onChange` listener dispatches a real `change` event into the void — the SSR markup
    // is "attachable" to Playwright well before it is actually interactive (observed: no title
    // field, no status text, "0 stored files" after setInputFiles, because nothing was
    // listening yet).
    await expect(page.getByTestId("upload-dropzone")).toBeVisible();

    await page.getByTestId("upload-input").setInputFiles(tempPath);
    await expect(page.getByTestId("upload-title")).toBeVisible({ timeout: 15_000 });
    await page.getByTestId("upload-submit").click();

    const statusRegion = page.getByTestId("upload-status");
    await expect(statusRegion).toHaveAttribute("role", "status");
    await expect(statusRegion).toContainText(
      "This file is larger than the maximum upload size allowed. Try again with a smaller file.",
      { timeout: 60_000 },
    );
    await expect(statusRegion).toContainText(/Support code: .+/);

    const errorEl = page.getByTestId("upload-error");
    await expect(errorEl).toContainText(/Support code: .+/);

    await page.screenshot({ path: shot("10-upload-error-1280.png") });
  } finally {
    fs.rmSync(tempPath, { force: true });
  }
}

// Team-lead follow-up (post-0013.2 focus-ring fix, 61df9d9): the visible ring now lives on the
// `.upload-control` LABEL itself via `:has(:focus-visible)` (globals.css) rather than requiring
// the label to be directly focusable — Tab moves real focus to the hidden `<input type=file>`
// inside it, and `:has(:focus-visible)` on the ancestor picks that up. Asserts the computed
// outline on `.upload-control` directly, per the team-lead's ask.
export async function uploadLabelFocusRingViaTab(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { href } = await agents.create("QA a11y focus ring label");

  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);
  // Wait for the page to actually finish hydrating before driving keyboard Tab — without this,
  // a Tab loop that starts immediately after `goto` returns can race the client bundle's
  // hydration (observed: the assertion below saw a stale "Loading agents…" fallback, not the
  // Data sources page, because Tab presses were consumed before React attached).
  await expect(page.getByTestId("upload-dropzone")).toBeVisible();

  let reached = false;
  for (let i = 0; i < 40; i++) {
    await page.keyboard.press("Tab");
    const testId = await page.evaluate(() => document.activeElement?.getAttribute("data-testid"));
    if (testId === "upload-input") {
      reached = true;
      break;
    }
  }
  expect(reached, "the upload input must be reachable via keyboard Tab").toBe(true);

  const outline = await page.evaluate(() => {
    const label = document.querySelector(".upload-control");
    if (!label) return null;
    const style = getComputedStyle(label);
    return { outlineStyle: style.outlineStyle, outlineWidth: style.outlineWidth };
  });
  expect(outline, ".upload-control must exist in the DOM").not.toBeNull();
  expect(
    outline!.outlineStyle,
    `.upload-control's computed outline must be visible once focus lands inside it (Tab reached ` +
      `the hidden file input) — observed outlineStyle="${outline?.outlineStyle}" ` +
      `outlineWidth="${outline?.outlineWidth}"`,
  ).not.toBe("none");
  expect(outline!.outlineWidth).not.toBe("0px");
}

export async function nonUuidDownloadSourceReturns400(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId } = await agents.create("QA download non-uuid source");

  const versionId = "00000000-0000-0000-0000-000000000000";
  const url =
    `/api/knowledge/download?ws=${WORKSPACE_ID}&agent=${agentId}` +
    `&source=not-a-real-uuid&version=${versionId}`;

  const resp = await page.request.get(url);
  expect(resp.status()).toBe(400);
  const body = await resp.json();
  expect(body.code).toBe("invalid_request");
  expect(body.message).toContain('"source"');
}

export { base as journeyTest };
