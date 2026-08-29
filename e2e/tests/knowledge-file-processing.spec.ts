import fs from "node:fs";
import path from "node:path";
import { test, expect } from "../fixtures";
import { OTHER_AGENT_ID, VIEWER_USER_EMAIL, multipartUpload, signIn, signInAs } from "./helpers";
import { apiContextFor, previewQuery, trainSource, waitForJob } from "./knowledge-files-steps";

// TASK-0012 (g) — e2e: API-driven upload -> train -> chunks exist -> preview shows extracted
// text; malicious/oversized/encrypted refusals (dispatch scope fence: this file, plus the three
// step functions added to knowledge-files-steps.ts). docs/specs/phase2-contracts.md §13.8's
// last sentence is the contract this file proves: "browser: API-driven upload of text and PDF
// fixtures -> Train -> file block shows scan status -> preview returns extracted chunk text;
// malicious/oversized/encrypted fixtures end in a failed job with the translated kind and no
// preview chunks (headless via INV-QA-0002's exact command, and headed)."
//
// Every scenario below creates its OWN fresh agent via the `agents` fixture (never the seeded
// demo agent) so `e2e/tests/fixture-disposal.spec.ts` stays meaningful: knowledge sources have
// no delete route in this phase (§12 — a finalized object/source is permanent), so the only
// thing a scenario here CAN dispose of is the agent it uploaded onto, and the `agents` fixture
// already does that automatically when each test ends (same pattern
// knowledge-durable-jobs.spec.ts uses for its own per-test agents).
//
// KNOWN GAP, reported rather than faked (dispatch: "if a scenario cannot be made real ... report
// that precisely and leave it out"): the dispatch's scenario 1 asks for a browser assertion that
// "the file block shows the scan word". `frontend/src/lib/knowledge-source-display.ts` defines
// `fileSummaryLine`/`scanResultLine` (the functions that would render "scan skipped"/"scan
// clean"/etc.) but NEITHER is called from any component — `SourceCard.tsx` (the only place a
// knowledge source renders in the UI right now) never reads `source.file` at all; the upload UI
// itself is TASK-0013 per this directory's own `knowledge-files.spec.ts` header comment. There is
// therefore no DOM element to assert the scan word against yet. `scan_status`/`scan_engine` are
// asserted via the API instead (which is what the file block would be rendering, once wired), and
// the browser assertions below check what IS actually wired: the source card's status badge and
// the retrieval-preview panel's rendered chunk text.
//
// FORMER SECOND KNOWN GAP, closed (TASK-0012 (d) follow-up): `_serialize_job`
// (api/routes/knowledge.py) now exposes `failure_kind` directly in the job JSON. Scenarios 3-5
// below assert `finishedJob.failure_kind` against the closed-set string AND keep the static
// translated-message regex assertion (both write through the same `translate` call, so keeping
// both catches a drift between the two).

const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";
const OTHER_WORKSPACE_ID = "00000000-0000-0000-0000-000000000003";

test.use({ requiresSeed: [{ id: OTHER_AGENT_ID, name: "Other Agent" }] });

const FIXTURES_DIR = path.resolve(__dirname, "..", "..", "tests", "fixtures", "files");

function readFixture(name: string): Buffer {
  return fs.readFileSync(path.join(FIXTURES_DIR, name));
}

function uniqueFilename(local: string, ext: string): string {
  return `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}-${local}.${ext}`;
}

function escapeRegExp(literal: string): string {
  return literal.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// errors.py USER_MESSAGES, verbatim (translate() appends " Support code: <request_id>"). Kept
// here as plain strings, not imported: this is a TypeScript e2e suite with no import path into
// the Python source, so the closed-set static sentence is the only stable cross-language
// contract available — exactly what `docs/specs/phase2-contracts.md` §13.8 calls "the translated
// kind", and what a builder actually sees.
const CONTENT_ENCRYPTED_MESSAGE =
  "This file is password-protected or encrypted and could not be processed. " +
  "Upload an unencrypted version and try again.";
const CONTENT_TYPE_MISMATCH_MESSAGE =
  "This file's contents do not match its declared type and could not be processed. " +
  "Check the file and try uploading it again.";
const PARSE_LIMIT_EXCEEDED_MESSAGE =
  "This file exceeds a processing limit (size, page count, or extracted content). " +
  "Try again with a smaller file.";

function translatedMessagePattern(staticSentence: string): RegExp {
  return new RegExp(`^${escapeRegExp(staticSentence)} Support code: .+$`);
}

// KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES's default (config.py / .env.example, both 209715200 —
// the live compose stack does not override it, confirmed via `docker compose exec worker env`).
// Overridable so a run against a stack that DOES override the setting still targets the real
// limit rather than a stale literal.
const PARSE_MAX_DECOMPRESSED_BYTES =
  Number(process.env.E2E_PARSE_MAX_DECOMPRESSED_BYTES) || 209_715_200;

/**
 * Builds a minimal, hand-assembled single-entry ZIP (stored/uncompressed method) whose CENTRAL
 * DIRECTORY declares an `uncompressed size` far larger than the actual bytes written — the exact
 * "declared size lies" shape `parser_policy._zip_policy` is built to catch: it sums
 * `ZipInfo.file_size` (read purely from the central directory) against
 * `max_decompressed_bytes` and refuses BEFORE ever calling `.read()`/`.extract()` on a member.
 * `tests/fixtures/files/oversized_members.zip` (group c) sums to ~10 KiB actual content, far
 * under the live 200 MiB default, so it cannot exercise this path — this generates the shape the
 * policy check actually cares about (a declared size over the cap) without needing to write
 * 200+ MiB of real bytes to disk or over the wire. CRC-32 is left as 0: `_zip_policy` returns as
 * soon as the declared-size sum exceeds the cap, before it ever opens/reads the member my code
 * would need a real CRC for.
 */
function buildOversizedDeclaredSizeZip(memberName: string, actualData: Buffer, declaredSize: number): Buffer {
  const nameBytes = Buffer.from(memberName, "ascii");
  const dosDate = 0x0021; // 1980-01-01 — arbitrary valid DOS date, never inspected by the policy check.

  const localHeader = Buffer.alloc(30 + nameBytes.length);
  localHeader.writeUInt32LE(0x04034b50, 0); // local file header signature
  localHeader.writeUInt16LE(20, 4); // version needed to extract
  localHeader.writeUInt16LE(0, 6); // general purpose bit flag
  localHeader.writeUInt16LE(0, 8); // compression method: stored
  localHeader.writeUInt16LE(0, 10); // mod time
  localHeader.writeUInt16LE(dosDate, 12); // mod date
  localHeader.writeUInt32LE(0, 14); // crc-32 (unused — see docstring)
  localHeader.writeUInt32LE(actualData.length, 18); // compressed size: the REAL bytes below
  localHeader.writeUInt32LE(declaredSize, 22); // uncompressed size: the LIE
  localHeader.writeUInt16LE(nameBytes.length, 26); // file name length
  localHeader.writeUInt16LE(0, 28); // extra field length
  nameBytes.copy(localHeader, 30);

  const localSection = Buffer.concat([localHeader, actualData]);

  const centralHeader = Buffer.alloc(46 + nameBytes.length);
  centralHeader.writeUInt32LE(0x02014b50, 0); // central directory file header signature
  centralHeader.writeUInt16LE(20, 4); // version made by
  centralHeader.writeUInt16LE(20, 6); // version needed to extract
  centralHeader.writeUInt16LE(0, 8); // general purpose bit flag
  centralHeader.writeUInt16LE(0, 10); // compression method: stored
  centralHeader.writeUInt16LE(0, 12); // mod time
  centralHeader.writeUInt16LE(dosDate, 14); // mod date
  centralHeader.writeUInt32LE(0, 16); // crc-32
  centralHeader.writeUInt32LE(actualData.length, 20); // compressed size
  centralHeader.writeUInt32LE(declaredSize, 24); // uncompressed size: the LIE, read by `ZipInfo.file_size`
  centralHeader.writeUInt16LE(nameBytes.length, 28); // file name length
  centralHeader.writeUInt16LE(0, 30); // extra field length
  centralHeader.writeUInt16LE(0, 32); // file comment length
  centralHeader.writeUInt16LE(0, 34); // disk number start
  centralHeader.writeUInt16LE(0, 36); // internal file attributes
  centralHeader.writeUInt32LE(0, 38); // external file attributes
  centralHeader.writeUInt32LE(0, 42); // relative offset of local header (first and only entry)
  nameBytes.copy(centralHeader, 46);

  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0); // end of central directory signature
  eocd.writeUInt16LE(0, 4); // number of this disk
  eocd.writeUInt16LE(0, 6); // disk where central directory starts
  eocd.writeUInt16LE(1, 8); // number of central directory records on this disk
  eocd.writeUInt16LE(1, 10); // total number of central directory records
  eocd.writeUInt32LE(centralHeader.length, 12); // size of central directory
  eocd.writeUInt32LE(localSection.length, 16); // offset of start of central directory
  eocd.writeUInt16LE(0, 20); // comment length

  return Buffer.concat([localSection, centralHeader, eocd]);
}

test("plain-text fixture: API upload -> train -> succeeded -> preview returns extracted chunk text; browser renders it as a text node", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId } = await agents.create("QA file processing plain");
  const api = await apiContextFor(page);
  try {
    const bytes = readFixture("plain.txt");
    const title = `e2e plain text ${Date.now()}`;
    const uploadResponse = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title,
      filename: uniqueFilename("plain", "txt"),
      bytes,
      contentType: "text/plain",
    });
    expect(uploadResponse.status()).toBe(201);
    const source = (await uploadResponse.json()).source;
    expect(source.file.scan_status).toBe("pending");

    const trainResponse = await trainSource(api, WORKSPACE_ID, agentId, source.id);
    expect(trainResponse.status()).toBe(202);
    const enqueuedJob = (await trainResponse.json()).job;

    const finishedJob = await waitForJob(api, WORKSPACE_ID, agentId, enqueuedJob.id);
    expect(finishedJob.status, `train job error: ${finishedJob.error}`).toBe("succeeded");
    expect(finishedJob.failure_kind).toBeNull();

    const getResponse = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${source.id}`);
    expect(getResponse.status()).toBe(200);
    const getBody = await getResponse.json();
    // KNOWLEDGE_MALWARE_SCANNER=none on the live worker (dispatch context) -> `skipped`/`none`.
    expect(getBody.source.file.scan_status).toBe("skipped");
    expect(getBody.source.file.scan_engine).toBe("none");
    expect(getBody.source.active_version, "a succeeded train must activate a version").not.toBeNull();

    const chunks = await previewQuery(api, WORKSPACE_ID, agentId, "plain text fixture", 10);
    const ownChunks = chunks.filter((c) => c.source.id === source.id);
    expect(ownChunks.length).toBeGreaterThanOrEqual(1);
    expect(ownChunks.some((c) => c.text.includes("plain text fixture"))).toBe(true);

    // Browser: the wired UI surface for this journey today is the source card's status badge
    // (Active, once train succeeded and a version activated) and the retrieval-preview panel —
    // see this file's header comment for the file-block/scan-word gap that is NOT wired yet.
    await page.goto(`/agents/${agentId}/build/data-sources`);
    await expect(page.getByTestId("source-title").filter({ hasText: title })).toBeVisible();
    const card = page.getByTestId("source-row").filter({ has: page.getByTestId("source-title").filter({ hasText: title }) });
    await expect(card.getByTestId("source-status")).toHaveText("Active");

    await page.getByTestId("retrieval-preview-query").fill("plain text fixture");
    await page.getByTestId("retrieval-preview-submit").click();
    const results = page.getByTestId("retrieval-preview-result");
    await expect(results.first()).toBeVisible();
    const resultText = results.first().locator("p.retrieval-preview__result-text");
    await expect(resultText).toContainText("plain text fixture");
    // Rendered as a plain text node, not parsed HTML/executed script (§8.3 (2)): the paragraph
    // has zero child ELEMENTS — React's default JSX child rendering (`{chunk.text}` in
    // RetrievalPreviewPanel.tsx) always escapes, so a chunk carrying `<script>`/`<a>` markup
    // would still show as this same zero-child-element text node, never execute or navigate.
    const childElementCount = await resultText.evaluate((el) => el.children.length);
    expect(childElementCount).toBe(0);
  } finally {
    await api.dispose();
  }
});

test("PDF fixture: API upload -> train -> succeeded -> preview returns the PDF's extracted text", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId } = await agents.create("QA file processing pdf");
  const api = await apiContextFor(page);
  try {
    const bytes = readFixture("tiny.pdf");
    const uploadResponse = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e pdf ${Date.now()}`,
      filename: uniqueFilename("tiny", "pdf"),
      bytes,
      contentType: "application/pdf",
    });
    expect(uploadResponse.status()).toBe(201);
    const source = (await uploadResponse.json()).source;

    const trainResponse = await trainSource(api, WORKSPACE_ID, agentId, source.id);
    expect(trainResponse.status()).toBe(202);
    const enqueuedJob = (await trainResponse.json()).job;

    const finishedJob = await waitForJob(api, WORKSPACE_ID, agentId, enqueuedJob.id);
    expect(finishedJob.status, `train job error: ${finishedJob.error}`).toBe("succeeded");
    expect(finishedJob.failure_kind).toBeNull();

    const getResponse = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${source.id}`);
    expect(getResponse.status()).toBe(200);
    const getBody = await getResponse.json();
    expect(getBody.source.active_version).not.toBeNull();

    const chunks = await previewQuery(api, WORKSPACE_ID, agentId, "Hello, world!", 10);
    const ownChunks = chunks.filter((c) => c.source.id === source.id);
    expect(ownChunks.length).toBeGreaterThanOrEqual(1);
    expect(ownChunks.some((c) => c.text.includes("Hello, world!"))).toBe(true);
  } finally {
    await api.dispose();
  }
});

test("encrypted PDF: train fails content_encrypted, no chunks, no active version", async ({ page, agents }) => {
  await signIn(page);
  const { id: agentId } = await agents.create("QA file processing encrypted");
  const api = await apiContextFor(page);
  try {
    const bytes = readFixture("encrypted.pdf");
    const uploadResponse = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e encrypted pdf ${Date.now()}`,
      filename: uniqueFilename("encrypted", "pdf"),
      bytes,
      contentType: "application/pdf",
    });
    expect(uploadResponse.status()).toBe(201);
    const source = (await uploadResponse.json()).source;

    const trainResponse = await trainSource(api, WORKSPACE_ID, agentId, source.id);
    expect(trainResponse.status()).toBe(202);
    const enqueuedJob = (await trainResponse.json()).job;

    const finishedJob = await waitForJob(api, WORKSPACE_ID, agentId, enqueuedJob.id);
    expect(finishedJob.status).toBe("failed");
    expect(finishedJob.failure_kind).toBe("content_encrypted");
    expect(finishedJob.error).toMatch(translatedMessagePattern(CONTENT_ENCRYPTED_MESSAGE));

    const getResponse = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${source.id}`);
    expect(getResponse.status()).toBe(200);
    expect((await getResponse.json()).source.active_version).toBeNull();

    const chunks = await previewQuery(api, WORKSPACE_ID, agentId, "encrypted pdf content", 10);
    expect(chunks.filter((c) => c.source.id === source.id)).toHaveLength(0);
  } finally {
    await api.dispose();
  }
});

test("ZIP declaring a decompressed size over KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES: train fails parse_limit_exceeded, no chunks", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId } = await agents.create("QA file processing oversized zip");
  const api = await apiContextFor(page);
  try {
    const bytes = buildOversizedDeclaredSizeZip(
      "big.bin",
      Buffer.from("small actual bytes"),
      PARSE_MAX_DECOMPRESSED_BYTES + 1024,
    );
    const uploadResponse = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e oversized zip ${Date.now()}`,
      filename: uniqueFilename("oversized", "zip"),
      bytes,
      contentType: "application/zip",
    });
    expect(uploadResponse.status()).toBe(201);
    const source = (await uploadResponse.json()).source;

    const trainResponse = await trainSource(api, WORKSPACE_ID, agentId, source.id);
    expect(trainResponse.status()).toBe(202);
    const enqueuedJob = (await trainResponse.json()).job;

    const finishedJob = await waitForJob(api, WORKSPACE_ID, agentId, enqueuedJob.id);
    expect(finishedJob.status).toBe("failed");
    expect(finishedJob.failure_kind).toBe("parse_limit_exceeded");
    expect(finishedJob.error).toMatch(translatedMessagePattern(PARSE_LIMIT_EXCEEDED_MESSAGE));

    const getResponse = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${source.id}`);
    expect(getResponse.status()).toBe(200);
    expect((await getResponse.json()).source.active_version).toBeNull();

    const chunks = await previewQuery(api, WORKSPACE_ID, agentId, "big bin content", 10);
    expect(chunks.filter((c) => c.source.id === source.id)).toHaveLength(0);
  } finally {
    await api.dispose();
  }
});

test("polyglot (PDF magic declared text/plain): train fails content_type_mismatch, no chunks", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId } = await agents.create("QA file processing polyglot");
  const api = await apiContextFor(page);
  try {
    const bytes = readFixture("polyglot.txt");
    const uploadResponse = await multipartUpload(api, {
      ws: WORKSPACE_ID,
      agent: agentId,
      title: `e2e polyglot ${Date.now()}`,
      filename: uniqueFilename("polyglot", "txt"),
      bytes,
      contentType: "text/plain",
    });
    expect(uploadResponse.status()).toBe(201);
    const source = (await uploadResponse.json()).source;

    const trainResponse = await trainSource(api, WORKSPACE_ID, agentId, source.id);
    expect(trainResponse.status()).toBe(202);
    const enqueuedJob = (await trainResponse.json()).job;

    const finishedJob = await waitForJob(api, WORKSPACE_ID, agentId, enqueuedJob.id);
    expect(finishedJob.status).toBe("failed");
    expect(finishedJob.failure_kind).toBe("content_type_mismatch");
    expect(finishedJob.error).toMatch(translatedMessagePattern(CONTENT_TYPE_MISMATCH_MESSAGE));

    const getResponse = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources/${source.id}`);
    expect(getResponse.status()).toBe(200);
    expect((await getResponse.json()).source.active_version).toBeNull();

    const chunks = await previewQuery(api, WORKSPACE_ID, agentId, "polyglot content", 10);
    expect(chunks.filter((c) => c.source.id === source.id)).toHaveLength(0);
  } finally {
    await api.dispose();
  }
});

test("viewer cannot train (403); a non-member gets a 404 on train identical to a nonexistent agent's", async ({
  page,
  agents,
}) => {
  // --- viewer: 403, same shape knowledge-files-steps.ts's viewer upload probe uses ---
  await signIn(page);
  const { id: agentId } = await agents.create("QA file processing viewer train");

  const viewerContext = await page.context().browser()!.newContext();
  const viewerPage = await viewerContext.newPage();
  try {
    await signInAs(viewerPage, VIEWER_USER_EMAIL);
    const viewerApi = await apiContextFor(viewerPage);
    try {
      const nonexistentSourceId = "00000000-0000-0000-0000-0000000000ff";
      const viewerTrainResponse = await trainSource(viewerApi, WORKSPACE_ID, agentId, nonexistentSourceId);
      expect(viewerTrainResponse.status()).toBe(403);
    } finally {
      await viewerApi.dispose();
    }
  } finally {
    await viewerContext.close();
  }

  // --- demo user: train on another workspace's agent 404s identically to a nonexistent agent
  // (require_membership resolves purely off workspace_id/session -- api/tenancy.py -- so the
  // agent id in the path plays no part; same proof shape
  // viewerForbiddenAndCrossTenantDownload404Identical already establishes for the download
  // route in this same directory, applied here to train). ---
  const api = await apiContextFor(page);
  try {
    const nonexistentSourceId = "00000000-0000-0000-0000-0000000000ff";

    const realOtherAgentResponse = await trainSource(api, OTHER_WORKSPACE_ID, OTHER_AGENT_ID, nonexistentSourceId);
    expect(realOtherAgentResponse.status()).toBe(404);
    const realOtherAgentBody = await realOtherAgentResponse.json();
    expect(realOtherAgentBody.code).toBe("not_found");

    const fabricatedAgentId = "00000000-0000-0000-0000-00000000dead";
    const fabricatedAgentResponse = await trainSource(api, OTHER_WORKSPACE_ID, fabricatedAgentId, nonexistentSourceId);
    expect(fabricatedAgentResponse.status()).toBe(404);
    const fabricatedAgentBody = await fabricatedAgentResponse.json();
    expect(fabricatedAgentBody.code).toBe("not_found");

    const { request_id: _rid1, ...realOtherAgentRest } = realOtherAgentBody;
    const { request_id: _rid2, ...fabricatedAgentRest } = fabricatedAgentBody;
    expect(realOtherAgentRest).toEqual(fabricatedAgentRest);
  } finally {
    await api.dispose();
  }
});
