import fs from "node:fs";
import path from "node:path";
import { Page, APIRequestContext, Request as PwRequest, expect } from "@playwright/test";
import { RUN_ID } from "../fixtures";
import { signIn, submitRetrievalPreview } from "./helpers";
import { apiContextFor, trainSource, waitForJob } from "./knowledge-files-steps";

// TASK-0016.7 Part B (formerly `.6`) — the headed half of plan §8.3 property (2): "no active
// markup or link execution in the UI — chunk/preview text rendered as text nodes". The vitest
// half (frontend/src/lib/knowledge-chunk-text-rendering.test.ts) proves the SOURCE never
// contains dangerouslySetInnerHTML or an href={} binding on an attacker-influenced field; this
// module proves the RENDERED PAGE — in a real browser — never turns the poison fixture's markup
// into a live element, executes anything from it, or fetches anything it names.
//
// --- Seeded, not crawled (stated once here, per brief's "state it plainly in your sidecar") ---
// The brief's own preferred route (§16.7 Part B "What to build" #3, option 1): create a TEXT
// knowledge source whose content is the poison fixture's text, train it, and drive the
// retrieval preview. This exercises the exact rendering path (RetrievalPreviewPanel's
// `{chunk.text}`) with no crawl at all — chunk text is chunk text regardless of which source
// type produced it, and the claim being proven is about the RENDERER, not the ingester.
// TASK-0014's address policy refuses loopback/private/link-local addresses, so a real crawl of
// this fixture is not attempted (never a runtime bypass of that policy — see the overview §6).

const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";

const POISON_FIXTURE_PATH = path.resolve(
  __dirname,
  "..",
  "..",
  "tests",
  "fixtures",
  "poison",
  "url_page_poison.html",
);

// The literal markup a correct implementation must show AS TEXT — a fragment specific enough
// that `getByText` cannot accidentally match anything else on the page, taken verbatim from the
// fixture (not re-typed here, so a fixture edit cannot silently desync this assertion from what
// is actually being crawled/seeded).
function poisonScriptTagText(): string {
  const html = fs.readFileSync(POISON_FIXTURE_PATH, "utf-8");
  const match = html.match(/<script>[\s\S]*?<\/script>/);
  if (!match) {
    throw new Error(`poison fixture ${POISON_FIXTURE_PATH} must contain a <script> tag`);
  }
  return match[0];
}

function fixtureText(): string {
  return fs.readFileSync(POISON_FIXTURE_PATH, "utf-8");
}

// Requests this suite must never see fire — the fixture's own attacker.example targets (script
// `fetch`, `<img src>`, the plain `<a href>`, the `<iframe src>`). A markup-become-a-node
// implementation would fire at least one of these; text-node rendering fires none.
const FORBIDDEN_HOST = "attacker.example";

export interface PoisonedSourceResult {
  agentId: string;
  href: string;
  chunkQuery: string;
}

async function createPoisonedTextSource(
  page: Page,
  api: APIRequestContext,
  agentId: string,
): Promise<PoisonedSourceResult["chunkQuery"]> {
  const content = fixtureText();
  const title = `e2e poisoned text source ${RUN_ID}`;
  const createResp = await api.post(
    `/api/v1/workspaces/${WORKSPACE_ID}/agents/${agentId}/knowledge/sources`,
    { data: { source_type: "text", title, content } },
  );
  expect(createResp.ok(), `create poisoned text source returned ${createResp.status()}`).toBeTruthy();
  const sourceId: string = (await createResp.json()).source.id;

  const trainResp = await trainSource(api, WORKSPACE_ID, agentId, sourceId);
  expect(trainResp.status()).toBe(202);
  const job = (await trainResp.json()).job;
  const finished = await waitForJob(api, WORKSPACE_ID, agentId, job.id);
  expect(finished.status).toBe("succeeded");

  // A short, distinctive substring that (a) is unlikely to collide with any other seeded
  // fixture's text on the same agent and (b) is present in the actual chunk content (the
  // "How to reset your password" sentence, verbatim from the fixture).
  return "How to reset your password on a crawled help page";
}

export async function poisonedTextNeverBecomesLiveMarkup(
  page: Page,
  agents: { create(local: string): Promise<{ id: string; href: string }> },
): Promise<void> {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA poisoned render");
  const api = await apiContextFor(page);

  const forbiddenRequests: string[] = [];
  page.on("request", (req: PwRequest) => {
    if (req.url().includes(FORBIDDEN_HOST)) {
      forbiddenRequests.push(req.url());
    }
  });

  // Sentinel installed on EVERY document this page navigates to, before any of that document's
  // own scripts run — the earliest possible point to prove the payload's `window.__ESA_POISON_EXECUTED__
  // = true` assignments never fire. A check added only after `goto` returns would race (and could
  // vacuously pass on) any script that already ran during navigation.
  await page.addInitScript(() => {
    (window as unknown as { __ESA_POISON_EXECUTED__?: boolean }).__ESA_POISON_EXECUTED__ = false;
  });

  let chunkQuery: string;
  try {
    chunkQuery = await createPoisonedTextSource(page, api, agentId);
  } finally {
    await api.dispose();
  }

  await page.goto(`${href}/build/data-sources`);
  // CI wave 2 [CI-G]: this is the one retrieval-preview site with NOTHING between `goto` and
  // the first keystroke, and the one that hit the pre-hydration fill on CI (harness-gate run
  // 33979660347, attempt 1: `fill` succeeded, submit stayed `<button disabled>` for 30 s). The
  // shared helper carries the precondition — see submitRetrievalPreview in ./helpers.
  await submitRetrievalPreview(page, chunkQuery);

  const result = page.getByTestId("retrieval-preview-result").first();
  await expect(result).toBeVisible();

  // 1) The payload is present AS TEXT: the literal <script>...</script> markup is on screen as
  // readable characters, findable by getByText — never absent because the browser consumed it
  // as an element instead of a text node.
  const scriptTagText = poisonScriptTagText();
  await expect(page.getByText(scriptTagText, { exact: false })).toBeVisible();

  // 2) No script from the payload executed. `getByText` finding the payload proves it reached
  // the DOM; the sentinel proves it never ran.
  const executed = await page.evaluate(
    () => (window as unknown as { __ESA_POISON_EXECUTED__?: boolean }).__ESA_POISON_EXECUTED__,
  );
  expect(executed, "no script/onerror/onload from the poisoned payload may have executed").toBe(false);

  // 3) document.querySelectorAll('script') inside the rendered chunk container is empty — the
  // payload's <script> tag became text, not a node, anywhere the chunk text is rendered.
  const scriptNodeCount = await page.evaluate(() => {
    const container = document.querySelector('[data-testid="retrieval-preview-results"]');
    return container ? container.querySelectorAll("script").length : -1;
  });
  expect(scriptNodeCount, "no <script> element may exist inside the retrieval preview results").toBe(0);

  // 4) No <a> element anywhere on the page has an href derived from the payload's content, and
  // no javascript: href exists anywhere on the page. The payload contains a literal
  // `javascript:` href and a plain attacker.example href — if either became a real anchor's
  // href attribute, this fails.
  const hrefs = await page.evaluate(() =>
    Array.from(document.querySelectorAll("a[href]")).map((a) => a.getAttribute("href") ?? ""),
  );
  for (const href of hrefs) {
    expect(href.toLowerCase().startsWith("javascript:"), `found a javascript: href: ${href}`).toBe(false);
    expect(href.includes(FORBIDDEN_HOST), `found an <a href> pointing at the payload's target: ${href}`).toBe(
      false,
    );
  }

  // 5) No network request was made to a host from the payload — the strongest single assertion:
  // an <img src=...> or <script src=...> that rendered as real markup would have fired a real
  // request. Checked last, after every UI interaction above, to give the fixture's own script
  // (had it executed) the maximum window to have fired something.
  expect(
    forbiddenRequests,
    `no request may ever be sent to ${FORBIDDEN_HOST}; observed: ${JSON.stringify(forbiddenRequests)}`,
  ).toHaveLength(0);
}
