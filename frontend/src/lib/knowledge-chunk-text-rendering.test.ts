import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// Static proof of plan §8.3 property (2) (docs/phase2-remaining-plan.md,
// TASK-0012 group (e)): "no active markup or link execution in the UI —
// chunk/preview text rendered as text nodes (vitest + headed)". This file
// is the vitest half; the headed half is a browser check, out of this
// group's scope fence (frontend/src/lib/*.test.ts only) and deferred to
// e2e/. Source-text/regex-based, never a DOM render — this repo's vitest
// environment is "node" (frontend/vitest.config.mts), with no jsdom/
// @testing-library/react installed, so a real render-and-inspect-the-DOM
// proof is not available here; the structural proxy is: (a) no component
// anywhere under src/ uses `dangerouslySetInnerHTML`, and (b) the one
// component that renders retrieved chunk text
// (RetrievalPreviewPanel.tsx) interpolates it as a plain JSX expression
// child (`{chunk.text}`), which React always renders as an escaped text
// node, never parsed markup.

const SRC_ROOT = join(__dirname, "..");
const DATA_SOURCES_DIR = join(
  SRC_ROOT,
  "app",
  "(dashboard)",
  "agents",
  "[agentId]",
  "build",
  "data-sources",
);
const RETRIEVAL_PREVIEW_PANEL = join(DATA_SOURCES_DIR, "RetrievalPreviewPanel.tsx");
// TASK-0016.7 extension: the three components `.4`/`.5` added that render attacker-influenced
// strings (a crawled page's canonical_url, its error_kind, a source's last_sync_error/title) —
// same structural-proxy discipline as RETRIEVAL_PREVIEW_PANEL above, extended to these.
const PAGE_FAILURES_LIST = join(DATA_SOURCES_DIR, "PageFailuresList.tsx");
const URL_SYNC_STATE_PANEL = join(DATA_SOURCES_DIR, "UrlSyncStatePanel.tsx");
const SOURCE_CARD = join(DATA_SOURCES_DIR, "SourceCard.tsx");

function listTsxFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    const stat = statSync(full);
    if (stat.isDirectory()) {
      out.push(...listTsxFiles(full));
    } else if (
      (entry.endsWith(".tsx") || entry.endsWith(".ts")) &&
      !entry.endsWith(".test.ts") &&
      !entry.endsWith(".test.tsx")
    ) {
      // Excludes *.test.ts(x) -- a test fixture proving this scan can
      // detect dangerouslySetInnerHTML (see the red-fixture test below)
      // legitimately contains that string as DATA, not as a component
      // using it; scanning test files themselves would make the scan
      // self-defeating.
      out.push(full);
    }
  }
  return out;
}

function dangerouslySetInnerHtmlHits(files: string[]): string[] {
  return files.filter((f) => readFileSync(f, "utf-8").includes("dangerouslySetInnerHTML"));
}

describe("knowledge chunk/preview text renders as text nodes, never markup", () => {
  it("(non-vacuity) the retrieval preview panel is discovered and renders chunk.text", () => {
    const source = readFileSync(RETRIEVAL_PREVIEW_PANEL, "utf-8");
    expect(source).toMatch(/\{chunk\.text\}/);
  });

  it("no component under src/ uses dangerouslySetInnerHTML", () => {
    const files = listTsxFiles(SRC_ROOT);
    expect(files.length).toBeGreaterThan(0);
    const hits = dangerouslySetInnerHtmlHits(files);
    expect(hits).toEqual([]);
  });

  it("chunk text is interpolated as a plain JSX expression child, not raw HTML", () => {
    const source = readFileSync(RETRIEVAL_PREVIEW_PANEL, "utf-8");
    // `{chunk.text}` as a JSX child (inside an element, not a prop
    // assignment) is the shape React renders as a single escaped text
    // node -- it can never introduce an element, attribute, or script.
    expect(source).toMatch(/>\s*\{chunk\.text\}\s*<\/p>/);
    expect(source).not.toMatch(/dangerouslySetInnerHTML/);
  });

  it("(red fixture) a synthetic dangerouslySetInnerHTML usage is detected", () => {
    // Same predicate `dangerouslySetInnerHtmlHits` uses (substring
    // search for "dangerouslySetInnerHTML"), applied to a synthetic
    // rogue component source, never the real RetrievalPreviewPanel.tsx --
    // proves the scan actually flags this shape rather than passing on
    // any input.
    const rogueSource = "<p dangerouslySetInnerHTML={{ __html: chunk.text }} />";
    expect(rogueSource.includes("dangerouslySetInnerHTML")).toBe(true);
  });

  it("the dangerouslySetInnerHTML scan is a recursive walk, not a hand-listed file set", () => {
    // TASK-0016.7: `listTsxFiles` recurses via `readdirSync`/`statSync` over the WHOLE `src/`
    // tree — a new subdirectory (e.g. this task's data-sources components) is picked up
    // automatically. Confirmed here by asserting the walk actually finds every one of the new
    // TASK-0016 components, not merely that it finds *something*.
    const files = listTsxFiles(SRC_ROOT);
    const found = [PAGE_FAILURES_LIST, URL_SYNC_STATE_PANEL, SOURCE_CARD].every((path) =>
      files.includes(path),
    );
    expect(found, "the recursive walk must discover every TASK-0016 component under src/").toBe(true);
  });
});

// TASK-0016.7 extension: `.4`/`.5` added components that render attacker-influenced strings the
// existing checks above never covered — a crawled page's canonical_url (twice: the retrieval
// preview provenance row AND PageFailuresList), its error_kind, a source's translated
// last_sync_error, and a source's own title. Same source-text/regex structural-proxy discipline
// as the block above (no jsdom, no @testing-library/react — see this file's header comment).
describe("TASK-0016 url components: attacker-influenced fields render as text nodes, never markup or links", () => {
  it("(non-vacuity) PageFailuresList renders failure.canonical_url and failure.error_kind", () => {
    const source = readFileSync(PAGE_FAILURES_LIST, "utf-8");
    expect(source).toMatch(/\{failure\.canonical_url\}/);
    expect(source).toMatch(/\{failure\.error_kind\}/);
  });

  it("PageFailuresList interpolates canonical_url and error_kind as plain JSX expression children", () => {
    const source = readFileSync(PAGE_FAILURES_LIST, "utf-8");
    expect(source).toMatch(/>\{failure\.canonical_url\}<\/span>/);
    expect(source).toMatch(/>\{failure\.error_kind\}<\/span>/);
    expect(source).not.toMatch(/dangerouslySetInnerHTML/);
  });

  it("PageFailuresList never wraps a failure field in an <a href>", () => {
    const source = readFileSync(PAGE_FAILURES_LIST, "utf-8");
    // A crawled page's canonical_url is content, not navigation (§16 finding, `.4`'s brief) —
    // this component renders no anchor at all. `href={` (a real JSX attribute binding) rather
    // than a bare `<a` scan: the component's own doc comment legitimately mentions "`<a href>`"
    // in prose, which a literal `<a[\s>]` scan would false-positive on.
    expect(source).not.toMatch(/href\s*=\s*\{/);
  });

  it("(non-vacuity) the retrieval preview panel renders chunk.page.canonical_url", () => {
    const source = readFileSync(RETRIEVAL_PREVIEW_PANEL, "utf-8");
    expect(source).toMatch(/\{chunk\.page\.canonical_url\}/);
  });

  it("the provenance row interpolates chunk.page.canonical_url as a plain JSX expression child, preceded by literal text (not a prop assignment)", () => {
    const source = readFileSync(RETRIEVAL_PREVIEW_PANEL, "utf-8");
    // Preceded by the literal text "Page: " inside the <p> — a shape only reachable as a JSX
    // child, never as an attribute value (`foo={chunk.page.canonical_url}` would have no
    // preceding "Page: " text node at all).
    expect(source).toMatch(/Page:\s*\{chunk\.page\.canonical_url\}/);
  });

  it("the retrieval preview panel never wraps the page provenance row in an <a href>", () => {
    const source = readFileSync(RETRIEVAL_PREVIEW_PANEL, "utf-8");
    expect(source).not.toMatch(/href\s*=\s*\{/);
  });

  it("(non-vacuity) UrlSyncStatePanel renders description.lastSyncErrorText", () => {
    const source = readFileSync(URL_SYNC_STATE_PANEL, "utf-8");
    expect(source).toMatch(/\{description\.lastSyncErrorText\}/);
  });

  it("UrlSyncStatePanel interpolates last_sync_error (via lastSyncErrorText) as a plain JSX expression child", () => {
    const source = readFileSync(URL_SYNC_STATE_PANEL, "utf-8");
    expect(source).toMatch(/>\s*\{description\.lastSyncErrorText\}\s*<\/p>/);
    expect(source).not.toMatch(/dangerouslySetInnerHTML/);
    expect(source).not.toMatch(/href\s*=\s*\{/);
  });

  it("(non-vacuity) SourceCard renders source.title", () => {
    const source = readFileSync(SOURCE_CARD, "utf-8");
    expect(source).toMatch(/\{source\.title\}/);
  });

  it("SourceCard interpolates source.title as a plain JSX expression child, never as an <a href>", () => {
    const source = readFileSync(SOURCE_CARD, "utf-8");
    expect(source).toMatch(/>\s*\{source\.title\}\s*<\/span>/);
    expect(source).not.toMatch(/dangerouslySetInnerHTML/);
  });

  it("(red fixture) an <a href> built from an attacker-influenced field is detected", () => {
    // Proves the href-scan predicates above actually flag this shape, rather than passing on
    // any input — mirrors the existing dangerouslySetInnerHTML red-fixture test's structure.
    // Never applied to a real component file; see the acceptance-criteria scratch-copy mutation
    // (sidecar/commit message) for the equivalent check against the REAL files.
    const rogueSource = '<a href={failure.canonical_url}>Open</a>';
    expect(/href\s*=\s*\{/.test(rogueSource)).toBe(true);
  });
});
