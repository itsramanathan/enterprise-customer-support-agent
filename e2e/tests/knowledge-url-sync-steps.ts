import fs from "node:fs";
import path from "node:path";
import { Client } from "pg";
import { Page, APIRequestContext, expect } from "@playwright/test";
import { databaseUrl } from "../fixtures";
import { DEMO_USER_EMAIL, signIn } from "./helpers";
import { apiContextFor, waitForJob, JobBody } from "./knowledge-files-steps";

// Screenshots default OUTSIDE the repository — same convention as
// `knowledge-file-journey-steps.ts` and `knowledge-sources-visual.spec.ts`,
// enforced by `tests/invariants/test_e2e_screenshot_dir_outside_repo.py`.
// Screenshots default OUTSIDE the repository — the convention
// tests/invariants/test_e2e_screenshot_dir_outside_repo.py enforces, so a headed run never
// dirties the tree the harness reports `tree_clean` for. The default must be a plain
// absolute string literal: the invariant reads this file statically and cannot resolve a
// computed expression such as path.join(os.tmpdir(), …) to a path, so it refuses one.
// The gate points E2E_SCREENSHOT_DIR at this run's
// .harness/evidence/<task_id>-<run_id>/screenshots/; this fallback applies only to a bare
// `npx playwright test`.
const SCREENSHOT_DIR =
  process.env.E2E_SCREENSHOT_DIR ?? "/private/tmp/esa-e2e-screenshots/0015-url-sync";
fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });

function shot(name: string): string {
  return path.join(SCREENSHOT_DIR, name);
}

// TASK-0015.8 — headed browser proof of the URL sync journey (overview §1, brief
// `.harness/briefs/TASK-0015.8.md`). Split steps from spec the way
// `knowledge-file-journey-steps.ts` / `knowledge-file-journey.spec.ts` do.
//
// ---------------------------------------------------------------------------
// Why this seeds through direct SQL instead of driving a real crawl
// ---------------------------------------------------------------------------
// TASK-0015 ships no create-URL-source route (TASK-0016 does; `crawl_config`
// is persistence-only here — migration 0011's docstring), so a URL source can
// only exist in this task via a fixture that writes it directly, exactly as
// `tests/api/test_knowledge_pages_repository.py`'s own `_insert_source`
// helper does.
//
// A REAL fetch was investigated and ruled out, not skipped for convenience:
//   - No compose service in this worktree serves static content the crawler
//     could reach (`docker-compose.yml` has no such service, and adding one
//     is `.7`'s file, not `.8`'s).
//   - `knowledge/url/address_policy.py` refuses loopback, private, link-local,
//     metadata and every ambiguous IPv4/IPv6 notation UNCONDITIONALLY — "the
//     forbidden ranges are deliberately not configurable... Revision 1's env
//     allowlist is withdrawn" (that module's own docstring). Any compose-
//     internal address (a bridge-network hostname resolves to a 172.x
//     address) is refused by design.
//   - `safe_http_fetcher.py`'s only seam is constructor-injected
//     Resolver/Connector Protocols ("No runtime bypass... the ONLY seams"),
//     reachable from a Python unit test, never from a live HTTP call against
//     the running compose stack a browser test drives.
//   - The brief explicitly forbids reaching the public internet from this
//     suite.
// So there is no honest way to make the deployed worker complete a REAL
// crawl from this e2e suite without weakening TASK-0014's kernel — the one
// thing every brief in this task says never to do. Per the brief's own
// fallback ("If no honest approach reaches a real fetch, prove claims 2 and
// 3 with the snapshot seeded through the repository/API... An honest
// narrower claim beats a bypass"), this module:
//   - seeds a pre-existing ACTIVE snapshot (page/page_version/membership/
//     chunk) directly, so claim 3 (provenance data) and the "unchanged on
//     failure" half of claim 2 have something real to assert against;
//   - still drives POST .../knowledge/sync for real, against a URL source
//     whose `crawl_config.seed_urls` is a literal private-range address
//     (`http://10.0.0.1/`) — so the enqueue -> worker-claims -> run-to-
//     terminal path is exercised for real, and the run legitimately
//     fails-closed at TASK-0014's policy layer (a live proof that policy is
//     enforced in the deployed worker, not bypassed for this test).
//
// This is a narrower claim than "the crawl succeeds" and is stated as such
// in the sidecar and the team-lead report, not just here.

const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";
export const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";

// A literal private-range IPv4 address: refused by `address_policy.py`
// before any socket or DNS activity, so the failure is instant and has zero
// external-network variance (no DNS flake risk).
const REFUSED_SEED_URL = "http://10.0.0.1/refused-by-policy";

function seedSuffix(): string {
  return Math.random().toString(36).slice(2, 10);
}

function vector(seed: number): number[] {
  return Array.from({ length: 64 }, (_, i) => Number((seed + i * 0.001).toFixed(6)));
}

function vectorLiteral(values: number[]): string {
  return "[" + values.join(",") + "]";
}

export interface SeededUrlSnapshot {
  sourceId: string;
  canonicalUrl: string;
  chunkText: string;
}

/**
 * Seeds one URL source that already carries an ACTIVE snapshot (one page,
 * one page version, one membership row, one chunk) plus a `crawl_config`
 * pointing at a policy-refused address — so a real POST /sync against it can
 * be driven without ever reaching a real network target. Everything lives
 * under the given agent, so the `agents` fixture's own cascade-delete on
 * teardown (`DELETE FROM agents WHERE id = ANY(...)`) disposes of every row
 * this function creates: no separate cleanup path to maintain or forget.
 */
export async function seedUrlSourceWithActiveSnapshot(
  workspaceId: string,
  agentId: string,
): Promise<SeededUrlSnapshot> {
  const suffix = seedSuffix();
  const canonicalUrl = `https://e2e-url-sync-${suffix}.invalid/docs`;
  const chunkText = `URL sync provenance fixture ${suffix}: warranty terms live at this page.`;

  const client = new Client({ connectionString: databaseUrl() });
  await client.connect();
  try {
    await client.query("BEGIN");

    const userRow = await client.query<{ id: string }>("SELECT id FROM users WHERE email = $1", [
      DEMO_USER_EMAIL,
    ]);
    if (userRow.rowCount === 0) {
      throw new Error(`seedUrlSourceWithActiveSnapshot: no user seeded for ${DEMO_USER_EMAIL}`);
    }
    const userId = userRow.rows[0].id;

    const sourceRow = await client.query<{ id: string }>(
      "INSERT INTO knowledge_sources " +
        "(id, workspace_id, agent_id, source_type, title, schedule_enabled, crawl_config) " +
        "VALUES (gen_random_uuid(), $1, $2, 'url', $3, true, $4::jsonb) RETURNING id",
      [
        workspaceId,
        agentId,
        `e2e url source ${suffix}`,
        JSON.stringify({ seed_urls: [REFUSED_SEED_URL] }),
      ],
    );
    const sourceId = sourceRow.rows[0].id;

    const versionRow = await client.query<{ id: string }>(
      "INSERT INTO knowledge_source_versions " +
        "(id, source_id, version, content_sha256, content, status, created_by) " +
        "VALUES (gen_random_uuid(), $1, 1, $2, '', 'staged', $3) RETURNING id",
      [sourceId, `e2e-seed-sha-${suffix}`, userId],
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
      [pageId, `e2e-page-sha-${suffix}`, chunkText, Buffer.byteLength(chunkText, "utf-8")],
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
      [workspaceId, agentId, sourceId, sourceVersionId, chunkText, vectorLiteral(vector(0.5)), pageVersionId],
    );

    await client.query("COMMIT");
    return { sourceId, canonicalUrl, chunkText };
  } catch (err) {
    await client.query("ROLLBACK");
    throw err;
  } finally {
    await client.end();
  }
}

export interface SyncResponseBody {
  enqueued: string[];
  already_queued: string[];
}

export async function postSync(
  api: APIRequestContext,
  ws: string,
  agentId: string,
): Promise<SyncResponseBody> {
  const resp = await api.post(`/api/v1/workspaces/${ws}/agents/${agentId}/knowledge/sync`, {
    data: {},
  });
  expect(resp.ok(), `POST .../knowledge/sync returned ${resp.status()}`).toBeTruthy();
  return (await resp.json()) as SyncResponseBody;
}

export interface RawPreviewChunk {
  chunk_id: string;
  text: string;
  score: number;
  source: { id: string; title: string | null; source_type: string | null; version_id: string; version: number | null };
  page?: { canonical_url: string; page_version_id: string; fetched_at: string };
}

export async function previewQueryRaw(
  api: APIRequestContext,
  ws: string,
  agentId: string,
  query: string,
): Promise<RawPreviewChunk[]> {
  const resp = await api.post(`/api/v1/workspaces/${ws}/agents/${agentId}/knowledge/retrieval-preview`, {
    data: { query },
  });
  expect(resp.ok(), `retrieval-preview returned ${resp.status()}`).toBeTruthy();
  const body = (await resp.json()) as { chunks: RawPreviewChunk[] };
  return body.chunks;
}

/**
 * Claim 2 — `POST .../knowledge/sync` enqueues, the worker claims and runs
 * the job to a terminal status, and (since the only seed url this fixture
 * can honestly offer is policy-refused — see the module header) the run
 * fails closed WITHOUT touching the pre-seeded active snapshot. A duplicate
 * POST while the first job is still in flight reports the source back in
 * `already_queued` rather than double-enqueueing it.
 */
export async function syncEnqueuesClaimsAndNeverClobbersTheActiveSnapshot(
  page: Page,
  agents: { create(local: string): Promise<{ id: string; href: string }> },
): Promise<void> {
  await signIn(page);
  const { id: agentId } = await agents.create("url-sync-smoke");
  const seed = await seedUrlSourceWithActiveSnapshot(WORKSPACE_ID, agentId);

  const api = await apiContextFor(page);
  try {
    const first = await postSync(api, WORKSPACE_ID, agentId);
    expect(first.enqueued, "first POST should enqueue exactly the one URL source").toHaveLength(1);
    expect(first.already_queued).toHaveLength(0);
    const jobId = first.enqueued[0];

    // Fired again immediately, before the worker has necessarily claimed the
    // first job: the route's own idempotency (ux_ingestion_jobs_one_open_per_source,
    // ON CONFLICT DO NOTHING) must report the source back in `already_queued`
    // rather than enqueue a second `source_sync` row for it.
    const second = await postSync(api, WORKSPACE_ID, agentId);
    expect(second.already_queued, "a source with a job in flight must not be re-enqueued").toContain(
      seed.sourceId,
    );

    // Bounded poll to a terminal status — never a fixed waitForTimeout
    // (adversarial case 7). The job legitimately fails: the seed url is a
    // literal private-range address, refused by TASK-0014's address policy
    // before any socket opens.
    const job: JobBody = await waitForJob(api, WORKSPACE_ID, agentId, jobId);
    expect(job.status).toBe("failed");
    expect(job.failure_kind, "a failed source_sync job must carry a translated failure kind").toBeTruthy();
    if (job.error) {
      expect(job.error).not.toMatch(/Traceback/);
    }

    // The pre-seeded active snapshot must be exactly what it was: a failed
    // sync run must never clobber (or tombstone, or replace) the existing
    // active snapshot's chunks.
    const chunks = await previewQueryRaw(api, WORKSPACE_ID, agentId, seed.chunkText.slice(0, 40));
    const match = chunks.find((c) => c.chunk_id !== undefined && c.text === seed.chunkText);
    expect(match, "the pre-seeded chunk must still be retrievable after the failed sync").toBeTruthy();
    expect(match?.page?.canonical_url).toBe(seed.canonicalUrl);
  } finally {
    await api.dispose();
  }
}

/**
 * Claim 3 — page provenance. The BACKEND correctly serializes
 * `page.canonical_url` for a URL chunk (§15.5) — proven both at the API
 * (the wire contract) and by driving the EXISTING retrieval-preview UI at
 * `/build/data-sources` to show what a viewer actually sees today.
 *
 * Finding reported to the orchestrator, stated plainly here rather than
 * silently worked around: `RetrievalPreviewPanel.tsx` (and the
 * `RetrievalChunk`/`RetrievalChunkSource` types it reads) render `chunk.text`
 * and `chunk.source.{title,version}` only — the `page` key TASK-0015.5 added
 * to the API response is not read by any frontend code at all (not
 * `frontend/src/lib/types.ts`'s `RetrievalChunk` interface, not the
 * component). So a canonical URL is NOT visible as text anywhere in the
 * browser today. Per the brief ("If the existing preview UI does not render
 * provenance, report it; do not add a component"), this function does not
 * add one. It asserts the two things that ARE true: the API carries the
 * canonical URL, and the existing UI renders the chunk text/source meta a
 * viewer sees today (unchanged, still correct) — and it does NOT assert
 * `getByText(canonicalUrl)` against the page, because that assertion would
 * be false.
 */
export async function previewApiCarriesPageProvenanceNotYetRenderedInUi(
  page: Page,
  agents: { create(local: string): Promise<{ id: string; href: string }> },
): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("url-sync-provenance");
  const seed = await seedUrlSourceWithActiveSnapshot(WORKSPACE_ID, agentId);

  const api = await apiContextFor(page);
  try {
    // API-level proof: the wire contract carries provenance.
    const queryText = seed.chunkText.slice(0, 40);
    const apiChunks = await previewQueryRaw(api, WORKSPACE_ID, agentId, queryText);
    const apiMatch = apiChunks.find((c) => c.text === seed.chunkText);
    expect(apiMatch, "seeded URL chunk must come back from retrieval-preview").toBeTruthy();
    expect(apiMatch?.page?.canonical_url).toBe(seed.canonicalUrl);
    expect(apiMatch?.page?.page_version_id).toBeTruthy();

    // Browser-level proof: what the EXISTING UI actually shows today.
    await page.goto(`${href}/build/data-sources`);
    await page.getByTestId("retrieval-preview-query").fill(queryText);
    await page.getByTestId("retrieval-preview-submit").click();
    const result = page.getByTestId("retrieval-preview-result").first();
    await expect(result).toContainText(seed.chunkText);
    // The chunk's source title is visible (existing behavior, unaffected by
    // TASK-0015) — this is what "provenance" means in the shipped UI today.
    await expect(result).toContainText(`e2e url source`);
    // TASK-0016.4 closed the gap this test used to document: the canonical URL IS now on
    // the page, as a visible text node (contracts §16.6's "page provenance is rendered").
    await expect(page.getByText(seed.canonicalUrl)).toBeVisible();
    await page.screenshot({ path: shot("01-retrieval-preview-url-chunk-page-url-rendered.png") });
  } finally {
    await api.dispose();
  }
}
