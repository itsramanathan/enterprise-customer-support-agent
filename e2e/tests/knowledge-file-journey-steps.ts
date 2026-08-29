import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { Page } from "@playwright/test";
import { test as base, expect, RUN_ID } from "../fixtures";
import { OTHER_AGENT_ID, VIEWER_USER_EMAIL, multipartUpload, signIn, signInAs } from "./helpers";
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

export const SCREENSHOT_DIR =
  process.env.E2E_SCREENSHOT_DIR ?? path.join(__dirname, "..", "screenshots-0013");
fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });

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
    expect(v2Resp.status()).toBe(201);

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

    await latestToggle.click();
    const latestText = page.getByTestId("version-preview-text-latest");
    await expect(latestText).toContainText("v2 content");

    await activeToggle.click();
    const activeText = page.getByTestId("version-preview-text-active");
    await expect(activeText).toContainText("v1 content");

    const latestBody = await latestText.innerText();
    const activeBody = await activeText.innerText();
    expect(
      latestBody,
      "Latest and Active previews must render different text — a UI that ignores `which` " +
        "passes neither",
    ).not.toBe(activeBody);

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

    await page.getByTestId("add-source-toggle").click();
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

    await page.reload();
    await expect(page.getByTestId("source-row")).toHaveCount(2);

    await page.getByTestId("source-filter-type").selectOption("file");
    await expect(page.getByTestId("source-row")).toHaveCount(1);
    await expect(page.getByTestId("file-row")).toBeVisible();
    await expect(page.getByTestId("source-filter-scan")).toBeVisible();

    // Wait for the async scan to leave "pending" so the scan filter is deterministic.
    let scanStatus = "pending";
    await expect
      .poll(
        async () => {
          const resp = await api.get(
            `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${sourceId}`,
          );
          const body = await resp.json();
          scanStatus = body.source.file.scan_status;
          return scanStatus;
        },
        { timeout: 20_000, message: "file scan_status never left pending" },
      )
      .not.toBe("pending");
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
    await expect(page.locator(".storage-bar__fill")).toBeVisible();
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
  const text = (await badge.innerText()).trim();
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

    await page.getByTestId("upload-input").setInputFiles(tempPath);
    await expect(page.getByTestId("upload-title")).toBeVisible();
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

export { base as journeyTest };
