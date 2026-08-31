import fs from "node:fs";
import path from "node:path";
import { Client } from "pg";
import { Page, APIRequestContext, expect } from "@playwright/test";
import { databaseUrl, RUN_ID } from "../fixtures";
import { DEMO_USER_EMAIL, OTHER_AGENT_ID, VIEWER_USER_EMAIL, signIn, signInAs } from "./helpers";
import { apiContextFor } from "./knowledge-files-steps";
import { noHorizontalScroll } from "./knowledge-file-journey-steps";
import { postSync, seedUrlSourceWithActiveSnapshot } from "./knowledge-url-sync-steps";

// TASK-0016.7 Part A — headed Playwright proofs at 1280/390 for the whole URL corpus journey
// (overview §4e, brief §"The journey to prove"). Every assertion lives here;
// `knowledge-url-journey.spec.ts` / `knowledge-url-journey-a11y.spec.ts` stay thin `test(...)`
// wrappers, following the `knowledge-file-journey-steps.ts` split precedent.
//
// Screenshots default OUTSIDE the repository (tests/invariants/test_e2e_screenshot_dir_outside_repo.py
// reads this literal statically) — the gate points E2E_SCREENSHOT_DIR at its own evidence dir;
// this fallback only applies to a bare `npx playwright test`.
const SCREENSHOT_DIR = process.env.E2E_SCREENSHOT_DIR ?? "/private/tmp/esa-e2e-screenshots/0016-url-journey";
fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });

function shot(name: string): string {
  return path.join(SCREENSHOT_DIR, name);
}

export const DESKTOP = { width: 1280, height: 900 };
export const NARROW = { width: 390, height: 844 };

const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";

export interface AgentOwner {
  create(local: string): Promise<{ id: string; href: string }>;
}

function suffix(): string {
  return Math.random().toString(36).slice(2, 10);
}

function vector(seed: number): number[] {
  return Array.from({ length: 64 }, (_, i) => Number((seed + i * 0.001).toFixed(6)));
}

function vectorLiteral(values: number[]): string {
  return "[" + values.join(",") + "]";
}

// --------------------------------------------------------------------------------------------
// Attaches an ACTIVE snapshot (a second, non-empty source_version plus one page/page_version/
// membership/chunk) onto an EXISTING url source — distinct from
// `knowledge-url-sync-steps.ts`'s `seedUrlSourceWithActiveSnapshot`, which always creates a
// brand-new source row from scratch. This journey needs BOTH halves on the SAME source: claim 1
// (create via the real UI form) and claims 2-4 (sync-state/provenance/config-edit against an
// active snapshot) — a source created through the form has version 1 (empty, per
// `api/routes/knowledge.py`'s own comment: "a url source's version 1 is empty — the snapshot
// arrives from a sync") and no active_version_id, so this function supplies the sync the address
// policy will not let this suite honestly perform (see this repo's overview §6: "real crawling
// is not provable here, by design"). Reuses the same page/page_version/membership/chunk INSERT
// shape `seedUrlSourceWithActiveSnapshot` uses, targeted at `sourceId` instead of a fresh row.
// --------------------------------------------------------------------------------------------
export interface AttachedSnapshot {
  canonicalUrl: string;
  chunkText: string;
  sourceVersionId: string;
}

export async function attachActiveSnapshotToUrlSource(
  workspaceId: string,
  agentId: string,
  sourceId: string,
): Promise<AttachedSnapshot> {
  const s = suffix();
  const canonicalUrl = `https://e2e-url-journey-${s}.invalid/docs`;
  const chunkText = `URL journey provenance fixture ${s}: warranty terms live at this page.`;

  const client = new Client({ connectionString: databaseUrl() });
  await client.connect();
  try {
    await client.query("BEGIN");

    const userRow = await client.query<{ id: string }>("SELECT id FROM users WHERE email = $1", [
      DEMO_USER_EMAIL,
    ]);
    if (userRow.rowCount === 0) {
      throw new Error(`attachActiveSnapshotToUrlSource: no user seeded for ${DEMO_USER_EMAIL}`);
    }
    const userId = userRow.rows[0].id;

    const maxVersionRow = await client.query<{ max: number }>(
      "SELECT COALESCE(MAX(version), 0) AS max FROM knowledge_source_versions WHERE source_id = $1",
      [sourceId],
    );
    const nextVersion = maxVersionRow.rows[0].max + 1;

    const versionRow = await client.query<{ id: string }>(
      "INSERT INTO knowledge_source_versions " +
        "(id, source_id, version, content_sha256, content, status, created_by) " +
        "VALUES (gen_random_uuid(), $1, $2, $3, '', 'active', $4) RETURNING id",
      [sourceId, nextVersion, `e2e-journey-seed-sha-${s}`, userId],
    );
    const sourceVersionId = versionRow.rows[0].id;

    await client.query("UPDATE knowledge_sources SET active_version_id = $1 WHERE id = $2", [
      sourceVersionId,
      sourceId,
    ]);

    const pageRow = await client.query<{ id: string }>(
      "INSERT INTO knowledge_pages (id, workspace_id, agent_id, source_id, canonical_url) " +
        "VALUES (gen_random_uuid(), $1, $2, $3, $4) RETURNING id",
      [workspaceId, agentId, sourceId, canonicalUrl],
    );
    const pageId = pageRow.rows[0].id;

    const pageVersionRow = await client.query<{ id: string }>(
      "INSERT INTO knowledge_page_versions " +
        "(id, page_id, http_status, content_sha256, content, byte_size) " +
        "VALUES (gen_random_uuid(), $1, 200, $2, $3, $4) RETURNING id",
      [pageId, `e2e-journey-page-sha-${s}`, chunkText, Buffer.byteLength(chunkText, "utf-8")],
    );
    const pageVersionId = pageVersionRow.rows[0].id;

    await client.query(
      "INSERT INTO knowledge_source_version_pages (source_version_id, page_version_id, ordinal) " +
        "VALUES ($1, $2, 0)",
      [sourceVersionId, pageVersionId],
    );

    await client.query(
      "INSERT INTO knowledge_chunks " +
        "(id, workspace_id, agent_id, source_id, source_version_id, ordinal, text, embedding, page_version_id) " +
        "VALUES (gen_random_uuid(), $1, $2, $3, $4, 0, $5, $6::vector, $7)",
      [workspaceId, agentId, sourceId, sourceVersionId, chunkText, vectorLiteral(vector(0.75)), pageVersionId],
    );

    await client.query("COMMIT");
    return { canonicalUrl, chunkText, sourceVersionId };
  } catch (err) {
    await client.query("ROLLBACK");
    throw err;
  } finally {
    await client.end();
  }
}

// --------------------------------------------------------------------------------------------
// Step 1 — add a website as a source through the REAL form. `.invalid` is an RFC 2606 reserved
// TLD (never resolves) — `classify_host_literal` (knowledge/url/address_policy.py) returns
// `None` for a hostname (a NAME, not an address literal), so create-time validation never 422s
// it (§0's "one seed url refused by the address policy" proof targets an IP LITERAL, not a
// name) — and it is honest: this suite never claims a real crawl was attempted or would
// succeed against it.
// --------------------------------------------------------------------------------------------
export async function createUrlSourceViaForm(
  page: Page,
  opts: { title: string; seedUrl: string },
): Promise<void> {
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-type-url").check();
  await expect(page.getByTestId("url-source-form")).toBeVisible();
  await page.getByTestId("url-source-form-title").fill(opts.title);
  await page.getByTestId("url-source-form-seed-urls").fill(opts.seedUrl);
  await page.getByTestId("url-source-form-submit").click();
  await expect(page.getByTestId("url-source-form")).toHaveCount(0, { timeout: 10_000 });
  // `getByTestId("source-title")`, not a blanket `getByText(title)` — TASK-0016.7 finding
  // (reported to the orchestrator, not fixed here: `SourcesBoard.tsx` is not this subtask's to
  // edit): a url source's version 1 is created staged/inactive by design
  // (api/routes/knowledge.py's own comment — "the snapshot arrives from a sync"), so
  // `needsRetrainAfterReenable`'s predicate (`disabled_at === null && needsTraining(source)`)
  // is true from the INSTANT a url source is created, before it was ever trained OR
  // re-enabled — `source-retrain-notice` renders immediately and ALSO contains the title text,
  // which a blanket `getByText(title)` matches ambiguously (strict-mode violation, observed).
  // The notice's own predicate comment claims this can't happen for a "never had an active
  // version" source; for url sources specifically, it does.
  await expect(page.getByTestId("source-title")).toContainText(opts.title);
}

async function findSourceIdByTitle(
  api: APIRequestContext,
  agentId: string,
  title: string,
): Promise<string> {
  const resp = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources`);
  expect(resp.ok(), `list sources returned ${resp.status()}`).toBeTruthy();
  const body = (await resp.json()) as { sources: Array<{ id: string; title: string }> };
  const match = body.sources.find((s) => s.title === title);
  if (!match) {
    throw new Error(`no source titled "${title}" found among ${body.sources.length} sources`);
  }
  return match.id;
}

// --------------------------------------------------------------------------------------------
// The full narrative (brief "The journey to prove", steps 1-6 — step 7's preview drawer is NOT
// attempted here: `SourceCard.tsx` only mounts `VersionPreview`/`version-preview-group` inside
// its `source.file ? (...) : null` branch (read in full while orienting for this subtask) —
// there is no mount point for a url source's latest/active preview anywhere in the shipped UI
// today. This is a real, unfixed gap (same class as TASK-0016.4's own "UrlSyncStatePanel not
// yet mounted" finding, which WAS fixed before this subtask started) reported in this
// subtask's sidecar rather than silently skipped or asserted against a component that isn't
// there — `SourceCard.tsx` is not in this subtask's `owned_paths`.
// --------------------------------------------------------------------------------------------
export async function runCorpusJourney(
  page: Page,
  agents: AgentOwner,
  viewport: { width: number; height: number },
): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA url journey");
  const api = await apiContextFor(page);
  const viewportTag = viewport.width === NARROW.width ? "390" : "1280";

  try {
    await page.setViewportSize(viewport);
    await page.goto(`${href}/build/data-sources`);
    await expect(page.getByTestId("sources-empty-state")).toBeVisible();
    await noHorizontalScroll(page);

    // 1. Add a website as a source. A long path — deliberately, to exercise the 390 "long
    // canonical URLs wrap rather than force sideways scroll" requirement — the seed URL itself
    // is rendered nowhere on this page (only crawl_config internals are), but the PROVENANCE
    // canonical_url below (step 3) is exactly this long, and `noHorizontalScroll` runs after
    // every step regardless.
    const s = suffix();
    const title = `e2e url journey ${viewportTag} ${RUN_ID} ${s}`;
    const seedUrl = `https://e2e-url-journey-${s}.invalid/docs/very/long/path/segment/that/must/wrap/or/ellipsize/rather/than/force/sideways/page/scroll/on/a/narrow/viewport`;
    await createUrlSourceViaForm(page, { title, seedUrl });
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot(`01-url-source-created-${viewportTag}.png`) });

    const sourceId = await findSourceIdByTitle(api, agentId, title);

    // 2. See what the sync did. Real crawling is not provable here (TASK-0014's address policy
    // refuses loopback/private/link-local addresses by design) — the active snapshot is seeded
    // through direct SQL, exactly as TASK-0015 .8 seeded its own (reused import, not
    // re-derived); stated here once, not re-asserted as a live crawl anywhere below.
    const snapshot = await attachActiveSnapshotToUrlSource(WORKSPACE_ID, agentId, sourceId);

    await page.reload();
    const syncPanel = page.getByTestId("url-sync-state");
    await expect(syncPanel).toBeVisible();
    await expect(page.getByTestId("url-sync-state-counts")).toContainText("1 pages");
    await expect(page.getByTestId("url-sync-state-counts")).toContainText("0 pages no longer on the site");
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot(`02-sync-state-${viewportTag}.png`) });

    // 3. See where an answer came from — the `page:` provenance row, canonical URL visible AS
    // TEXT (never a link; the vitest half already proves the source never binds it to href).
    await page.getByTestId("retrieval-preview-query").fill(snapshot.chunkText.slice(0, 40));
    await page.getByTestId("retrieval-preview-submit").click();
    const result = page.getByTestId("retrieval-preview-result").first();
    await expect(result).toContainText(snapshot.chunkText);
    const provenance = result.getByTestId("retrieval-preview-result-page");
    await expect(provenance).toBeVisible();
    await expect(provenance).toContainText(snapshot.canonicalUrl);
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot(`03-provenance-${viewportTag}.png`) });

    // 4. Edit the crawl config. This is the single most valuable assertion in this subtask
    // (reviewer adversarial case 1): the ACTIVE VERSION must stay exactly what it was — same
    // version number, same content hash — because §16.2 says a crawl_config edit affects only
    // the NEXT sync.
    const beforeVersionText = await page.getByTestId("source-active-version").innerText();
    expect(beforeVersionText).toContain("Active:");

    await page.getByTestId("source-edit-button").click();
    const maxPagesInput = page.getByTestId("url-source-form-max-pages");
    await expect(maxPagesInput).toBeVisible();
    await maxPagesInput.fill("7");
    await page.getByTestId("url-source-form-submit").click();
    await expect(page.getByTestId("url-source-form")).toHaveCount(0, { timeout: 10_000 });

    await page.reload();
    const afterVersionText = await page.getByTestId("source-active-version").innerText();
    expect(
      afterVersionText,
      "editing crawl_config must never move, replace or clear the active version — " +
        `before="${beforeVersionText}" after="${afterVersionText}"`,
    ).toBe(beforeVersionText);
    // §17.2's exact wording is scoped to the (unmounted, see this function's own doc comment)
    // preview drawer, but "still serving its current snapshot" is also provable here: the same
    // active version means the card's own status line still reads "Active", not a staged/needs-
    // training state a cleared pointer would produce.
    await expect(page.getByTestId("source-active-version")).not.toContainText("version staged");
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot(`04-config-edit-active-unchanged-${viewportTag}.png`) });

    // 5. Find it. Search by a substring of the seed host, filter by type `url`; the filtered
    // view survives a reload because it lives in the URL, never client-only state.
    await page.getByTestId("source-filter-q").fill(s);
    await page.getByTestId("source-filter-q-submit").click();
    await page.waitForURL(new RegExp(`q=${s}`));
    await expect(page.getByTestId("source-row")).toHaveCount(1, { timeout: 10_000 });
    await expect(page.getByTestId("source-title")).toContainText(title);

    await page.getByTestId("source-filter-type").selectOption("url");
    await page.waitForURL(/source_type=url/);
    await expect(page.getByTestId("source-row")).toHaveCount(1);

    await page.reload();
    await expect(page.getByTestId("source-filter-q")).toHaveValue(s);
    await expect(page.getByTestId("source-filter-type")).toHaveValue("url");
    await expect(page.getByTestId("source-row")).toHaveCount(1);
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot(`05-filter-survives-reload-${viewportTag}.png`) });

    // Clear the filter for the bulk step below (bulk operates on the current page's rows).
    await page.goto(`${href}/build/data-sources`);
    await expect(page.getByTestId("source-row")).toHaveCount(1);

    // 6. Do several at once — disable with the typed count confirmation, then re-enable.
    await page.getByTestId("source-select-checkbox").check();
    const bar = page.getByTestId("bulk-action-bar");
    await expect(bar).toBeVisible();

    if (viewport.width === NARROW.width) {
      // 390-specific: the bar must not cover the row it acts on.
      const rowBox = await page.getByTestId("sources-board-row").first().boundingBox();
      const barBox = await bar.boundingBox();
      expect(rowBox, "row must have a bounding box").not.toBeNull();
      expect(barBox, "bulk action bar must have a bounding box").not.toBeNull();
      expect(
        rowBox!.y + rowBox!.height <= barBox!.y,
        `bulk action bar (top ${barBox!.y}) must not cover the row it acts on (bottom ` +
          `${rowBox!.y + rowBox!.height})`,
      ).toBe(true);
      await expect(page.getByTestId("bulk-selected-count")).toBeVisible();
    }

    await page.getByTestId("bulk-disable-button").click();
    const dialog = page.getByTestId("bulk-disable-confirm");
    await expect(dialog).toBeVisible();
    const confirmInput = page.getByTestId("bulk-disable-confirm-input");
    await expect(confirmInput).toBeFocused();

    if (viewport.width === NARROW.width) {
      // 390-specific: the confirmation input must stay reachable — not pushed off-screen.
      const inputBox = await confirmInput.boundingBox();
      expect(inputBox, "confirm input must have a bounding box").not.toBeNull();
      expect(
        inputBox!.y >= 0 && inputBox!.y + inputBox!.height <= viewport.height,
        `confirm input (y=${inputBox!.y}, h=${inputBox!.height}) must stay within the ${viewport.height}px viewport`,
      ).toBe(true);
    }

    await confirmInput.fill("1");
    await page.getByTestId("bulk-disable-confirm-submit").click();
    // TASK-0016.7 finding (reported to the orchestrator, not fixed here — `BulkActionBar.tsx`
    // is `.5`'s, not this subtask's): `SourcesBoard.onActionComplete` clears the selection in
    // the SAME state update as the bar's own `setLastResults`, so `count === 0`'s early return
    // (`BulkActionBar.tsx`'s own first line of JSX logic) fires before the summary block is ever
    // reached — `bulk-action-summary` is structurally unreachable after any bulk action that
    // succeeds, confirmed by a 5s timeout finding it never rendered. The real mutation succeeds
    // regardless (verified below via reload + the row's own status badge); only the SUMMARY
    // text is unreachable.
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot(`06-bulk-disabled-${viewportTag}.png`) });

    await page.reload();
    await expect(page.getByTestId("source-status")).toHaveText(/Disabled/i);

    // Re-enable: enable clears BOTH disabled_at and active_version_id (§16.4), so the row now
    // needs training again — `mustTrainAgainNoticeSurvivesReload` (a separate, frozen-titled
    // test) is the durable-notice proof; this step only confirms the enable action itself works
    // end to end inside the full journey.
    await page.getByTestId("source-select-checkbox").check();
    await page.getByTestId("bulk-enable-button").click();
    await noHorizontalScroll(page);
    await page.screenshot({ path: shot(`07-bulk-enabled-${viewportTag}.png`) });
    await page.reload();
    await expect(page.getByTestId("source-status")).not.toHaveText(/Disabled/i);
    await expect(page.getByTestId("source-retrain-notice")).toBeVisible();
  } finally {
    await api.dispose();
  }
}

// --------------------------------------------------------------------------------------------
// "a viewer cannot bulk disable or enable and a non-member sees the tenancy 404" (frozen title)
// --------------------------------------------------------------------------------------------
export async function viewerCannotBulkAndNonMemberSeesTenancy404(
  page: Page,
  agents: AgentOwner,
): Promise<void> {
  await signIn(page);
  const { href } = await agents.create("QA url viewer tenancy");
  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);
  await createUrlSourceViaForm(page, {
    title: `e2e url viewer source ${RUN_ID}`,
    seedUrl: `https://e2e-url-viewer-${suffix()}.invalid/docs`,
  });

  const viewerContext = await page.context().browser()!.newContext();
  const viewerPage = await viewerContext.newPage();
  try {
    await viewerPage.setViewportSize(DESKTOP);
    await signInAs(viewerPage, VIEWER_USER_EMAIL);
    await viewerPage.goto(`${href}/build/data-sources`);
    await expect(viewerPage.getByTestId("source-row")).toBeVisible();

    // No mutating controls reach the DOM at all for a viewer — not merely disabled ones. A
    // control that renders and then 403s teaches the operator the system is broken rather than
    // that they lack permission (risk.yaml M8 trio 1/3).
    await expect(viewerPage.getByTestId("source-select-checkbox")).toHaveCount(0);
    await expect(viewerPage.getByTestId("sources-select-all")).toHaveCount(0);
    await expect(viewerPage.getByTestId("bulk-action-bar")).toHaveCount(0);
    await expect(viewerPage.getByTestId("add-source-toggle")).toHaveCount(0);
    await expect(viewerPage.getByTestId("source-disable-button")).toHaveCount(0);

    // A non-member (this suite's signed-in identity, on the OTHER agent it is not a member of)
    // sees the identical tenancy 404 the file journey already proves for the same seeded
    // fixture — same surface, extended to the url board.
    const response = await viewerPage.goto(`/agents/${OTHER_AGENT_ID}/build/data-sources`);
    expect(response?.ok()).toBeTruthy();
    const panel = viewerPage.locator(".state-panel--error[role='alert']");
    await expect(panel).toBeVisible();
    await expect(panel.locator(".state-panel__description")).toContainText(
      `Agent ${OTHER_AGENT_ID} was not found.`,
    );
    await expect(viewerPage.getByTestId("sources-list")).toHaveCount(0);
  } finally {
    await viewerContext.close();
  }
}

// --------------------------------------------------------------------------------------------
// "a transport failure on the bulk call is reported and disables nothing" (frozen title)
//
// `BulkActionBar` calls `runBulkSourceAction` — a Next.js Server Action ("use server" in
// bulk-actions.ts). The BROWSER's only visible network activity for that call is its own POST
// back to the Next origin (the Server Action invocation, carrying a `Next-Action` request
// header) — the actual `POST .../sources:bulk` to the backend happens server-side, inside the
// Node process, and is never visible to Playwright's page.route (same limitation
// e2e/fixtures.ts's own header comment names for agent creation: "creation goes through the
// Next.js server ... the browser never sees a request to /api/v1/..."). So this test aborts the
// BROWSER-visible Server Action POST itself — a real transport failure from the operator's own
// browser, at the one layer this suite can honestly reach without weakening any policy.
// --------------------------------------------------------------------------------------------
export async function transportFailureOnBulkReportsAndDisablesNothing(
  page: Page,
  agents: AgentOwner,
): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA url transport failure");
  const api = await apiContextFor(page);
  let sourceId = "";
  try {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${href}/build/data-sources`);
    const title = `e2e url transport failure ${RUN_ID}`;
    await createUrlSourceViaForm(page, {
      title,
      seedUrl: `https://e2e-url-transport-${suffix()}.invalid/docs`,
    });
    sourceId = await findSourceIdByTitle(api, agentId, title);

    await page.getByTestId("source-select-checkbox").check();
    await page.getByTestId("bulk-disable-button").click();
    const confirmInput = page.getByTestId("bulk-disable-confirm-input");
    await expect(confirmInput).toBeFocused();
    await confirmInput.fill("1");

    // Abort exactly the Server Action's own POST — not every request (a global abort would
    // also kill the page's own navigation/asset requests and prove nothing specific).
    await page.route("**/*", async (route) => {
      const req = route.request();
      if (req.method() === "POST" && req.headers()["next-action"]) {
        await route.abort("failed");
      } else {
        await route.continue();
      }
    });

    await page.getByTestId("bulk-disable-confirm-submit").click();
    const errorEl = page.getByTestId("bulk-action-error");
    await expect(errorEl).toBeVisible({ timeout: 15_000 });
    await expect(errorEl).toHaveAttribute("role", "alert");
    const errorText = (await errorEl.textContent()) ?? "";
    expect(errorText.trim().length, "the transport-failure error must not be empty").toBeGreaterThan(0);
    // Never claims success — no summary block ("N disabled") for a call that never got a
    // response.
    await expect(page.getByTestId("bulk-action-summary")).toHaveCount(0);

    await page.unrouteAll({ behavior: "ignoreErrors" });
  } finally {
    await api.dispose();
  }

  // Nothing was changed: confirmed against the BACKEND directly (never the frontend's own
  // possibly-stale cache), through a fresh API context this test controls.
  const verifyApi = await apiContextFor(page);
  try {
    const resp = await verifyApi.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${sourceId}`,
    );
    expect(resp.ok()).toBeTruthy();
    const body = await resp.json();
    expect(
      body.source.disabled_at,
      "a bulk call whose transport failed must disable nothing on the backend",
    ).toBeNull();
  } finally {
    await verifyApi.dispose();
  }

  await page.reload();
  await expect(page.getByTestId("source-status")).not.toHaveText(/Disabled/i);
}

// --------------------------------------------------------------------------------------------
// "the must train again notice survives a reload and names its source row" (frozen title)
// --------------------------------------------------------------------------------------------
export async function mustTrainAgainNoticeSurvivesReload(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA url retrain notice");
  const api = await apiContextFor(page);
  try {
    await page.setViewportSize(DESKTOP);
    const seed = await seedUrlSourceWithActiveSnapshot(WORKSPACE_ID, agentId);

    // Disable, then re-enable through the real UI — enable clears active_version_id (§16.4),
    // which is exactly the "re-enabled and has no active version" shape this notice describes.
    // `bulk-action-summary` is never asserted here: TASK-0016.7 finding (reported to the
    // orchestrator, not fixed here — `BulkActionBar.tsx` is `.5`'s) — `SourcesBoard`'s own
    // `onActionComplete` clears the selection in the same state update as the bar's
    // `setLastResults`, so the `count === 0` early return fires before the summary block is
    // ever reached; it is structurally unreachable after a successful bulk action. Completion
    // is confirmed the honest way instead: poll the BACKEND directly, then reload the UI.
    await page.goto(`${href}/build/data-sources`);
    await expect(page.getByTestId("source-row")).toBeVisible();
    await page.getByTestId("source-select-checkbox").check();
    await page.getByTestId("bulk-disable-button").click();
    const confirmInput = page.getByTestId("bulk-disable-confirm-input");
    await confirmInput.fill("1");
    await page.getByTestId("bulk-disable-confirm-submit").click();

    await expect
      .poll(
        async () => {
          const resp = await api.get(
            `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${seed.sourceId}`,
          );
          return (await resp.json()).source.disabled_at;
        },
        { timeout: 15_000, message: "bulk disable never reached the backend" },
      )
      .not.toBeNull();

    await page.reload();
    await expect(page.getByTestId("source-select-checkbox")).toBeVisible();
    await page.getByTestId("source-select-checkbox").check();
    await page.getByTestId("bulk-enable-button").click();

    await expect
      .poll(
        async () => {
          const resp = await api.get(
            `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${seed.sourceId}`,
          );
          return (await resp.json()).source.disabled_at;
        },
        { timeout: 15_000, message: "bulk enable never reached the backend" },
      )
      .toBeNull();
    await page.reload();

    const notice = page.getByTestId("source-retrain-notice");
    await expect(notice).toBeVisible();
    await expect(notice).toHaveAttribute("role", "status");
    // Names its source row — not floating generic text a screen reader would read out of
    // context (the whole point of §16.4's "was re-enabled" wording naming the actual title).
    const titleFragment = "e2e url source"; // seedUrlSourceWithActiveSnapshot's own title prefix
    await expect(notice).toContainText(titleFragment);
    await expect(notice).toContainText("trained again");

    // Durable — present after a reload, not a toast (brief §5, risk.yaml).
    await page.reload();
    const noticeAfterReload = page.getByTestId("source-retrain-notice");
    await expect(noticeAfterReload).toBeVisible();
    await expect(noticeAfterReload).toContainText(titleFragment);
    await expect(noticeAfterReload).toContainText("trained again");

    // Backend confirmation for the exact row this notice names — §16.4's real mechanism, not
    // just its UI symptom.
    const getResp = await api.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${seed.sourceId}`,
    );
    expect(getResp.ok()).toBeTruthy();
    const body = await getResp.json();
    expect(body.source.disabled_at, "re-enabled source must have disabled_at cleared").toBeNull();
    expect(
      body.source.active_version,
      "re-enabled source must have NO active version — that absence is what this notice reports",
    ).toBeNull();
  } finally {
    await api.dispose();
  }
}

// --------------------------------------------------------------------------------------------
// "already queued sources are reported as a normal outcome and not as a failure" (frozen title)
//
// The `POST .../knowledge/sync` route has no UI trigger anywhere in the shipped product (no
// component calls `apiClient` against `/knowledge/sync` — grepped, confirmed absent) — this
// route is scheduler-driven, not operator-driven. So "not rendered as a failure" is proven the
// only honest way available: the wire-level claim (an already-queued source gets a 200 with the
// id in `already_queued`, never a 409/error) is asserted directly against the API — TASK-0015
// `.8`'s own `postSync`, reused rather than re-derived — and the SAME source, viewed in the
// browser while its sync job is still in flight, shows no error badge, no red status, and no
// retry prompt anywhere on its row: there is no dedicated already_queued indicator to fail to
// render, and the absence of any negative one IS the claim.
// --------------------------------------------------------------------------------------------
export async function alreadyQueuedIsNormalOutcome(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA url already queued");
  const api = await apiContextFor(page);
  try {
    const seed = await seedUrlSourceWithActiveSnapshot(WORKSPACE_ID, agentId);

    // `enqueued` carries JOB ids, not source ids (api/routes/knowledge_sync.py's own
    // `[str(job_id) for job_id in result.enqueued]`) — `already_queued` is the source-id list.
    const first = await postSync(api, WORKSPACE_ID, agentId);
    expect(first.enqueued).toHaveLength(1);
    expect(first.already_queued).toHaveLength(0);

    const second = await postSync(api, WORKSPACE_ID, agentId);
    expect(second.already_queued, "a source with a job in flight must come back already_queued, not fail").toContain(
      seed.sourceId,
    );

    await page.setViewportSize(DESKTOP);
    await page.goto(`${href}/build/data-sources`);
    const row = page.getByTestId("source-row").first();
    await expect(row).toBeVisible();
    // No error surface, no red/failed status, on a source whose only "problem" is a
    // caller-side duplicate sync request the backend already reports as a normal outcome.
    await expect(row.getByTestId("source-error")).toHaveCount(0);
    await expect(row.getByTestId("source-status")).not.toHaveText(/Fail|Error/i);
  } finally {
    await api.dispose();
  }
}

// --------------------------------------------------------------------------------------------
// a11y spec steps
// --------------------------------------------------------------------------------------------

export async function typedCountConfirmationKeyboardReachableWithAccessibleName(
  page: Page,
  agents: AgentOwner,
): Promise<void> {
  await signIn(page);
  const { href } = await agents.create("QA url a11y typed count");
  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);
  await createUrlSourceViaForm(page, {
    title: `e2e url a11y typed count ${RUN_ID}`,
    seedUrl: `https://e2e-url-a11y-count-${suffix()}.invalid/docs`,
  });

  await page.getByTestId("source-select-checkbox").check();
  await page.getByTestId("bulk-disable-button").click();

  // Reachable by keyboard: BulkActionBar moves real focus to the count input as soon as the
  // dialog opens (no Tab hunting needed — the component's own useEffect does this), and the
  // whole confirmation completes via the keyboard alone from here: type, Enter.
  const confirmInput = page.getByTestId("bulk-disable-confirm-input");
  await expect(confirmInput).toBeFocused();

  // Accessible name states BOTH the action and the count (risk.yaml M8 trio 3/3) — the count
  // IS the safety mechanism.
  await expect(page.getByRole("textbox", { name: /Type 1 to disable 1 source/ })).toBeVisible();
  const ariaLabel = await confirmInput.getAttribute("aria-label");
  expect(ariaLabel).toContain("disable");
  expect(ariaLabel).toContain("1");

  // The gate is real, not decorative: a wrong typed count makes NO network call at all — the
  // Server Action never fires (reviewer adversarial case 4).
  let bulkCallSeen = false;
  await page.route("**/*", async (route) => {
    const req = route.request();
    if (req.method() === "POST" && req.headers()["next-action"]) {
      bulkCallSeen = true;
    }
    await route.continue();
  });
  await page.keyboard.type("2");
  await expect(page.getByTestId("bulk-disable-confirm-submit")).toBeDisabled();
  await page.keyboard.press("Enter");
  await page.waitForTimeout(300);
  expect(bulkCallSeen, "a wrong typed count must never fire the bulk Server Action").toBe(false);
  await expect(page.getByTestId("bulk-disable-confirm")).toBeVisible();

  // Now complete it for real, keyboard-only: clear, type the correct count, Enter.
  bulkCallSeen = false;
  await confirmInput.fill("");
  await page.keyboard.type("1");
  await page.keyboard.press("Enter");
  // `bulk-action-summary` is not asserted here: TASK-0016.7 finding (reported to the
  // orchestrator, not fixed here — `BulkActionBar.tsx` is `.5`'s) — the summary block is
  // structurally unreachable after a successful bulk action (see `runCorpusJourney`'s own note
  // on this). The Server Action firing IS the completion signal this test can honestly read.
  await expect
    .poll(() => bulkCallSeen, { timeout: 10_000, message: "the correct typed count must fire the bulk Server Action" })
    .toBe(true);
  await expect(page.getByTestId("bulk-disable-confirm")).toHaveCount(0);

  await page.unrouteAll({ behavior: "ignoreErrors" });
  await page.reload();
  await expect(page.getByTestId("source-status")).toHaveText(/Disabled/i);
}

export async function headerCheckboxAccessibleNameSaysOnThisPage(page: Page, agents: AgentOwner): Promise<void> {
  await signIn(page);
  const { href } = await agents.create("QA url a11y header checkbox");
  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);
  await createUrlSourceViaForm(page, {
    title: `e2e url a11y header checkbox ${RUN_ID}`,
    seedUrl: `https://e2e-url-a11y-header-${suffix()}.invalid/docs`,
  });

  const header = page.getByRole("checkbox", { name: /Select all \d+ on this page/ });
  await expect(header).toBeVisible();
  const ariaLabel = await page.getByTestId("sources-select-all").getAttribute("aria-label");
  expect(ariaLabel).toMatch(/on this page$/);
  // Never implies "everything matching the filter" — the label carries the visible page count,
  // never the word "all matching" or similar.
  expect(ariaLabel).not.toMatch(/matching/i);

  await header.check();
  await expect(page.getByTestId("source-select-checkbox")).toBeChecked();
  await expect(page.getByTestId("bulk-selected-count")).toContainText("1 selected");
}
