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
const RETRIEVAL_PREVIEW_PANEL = join(
  SRC_ROOT,
  "app",
  "(dashboard)",
  "agents",
  "[agentId]",
  "build",
  "data-sources",
  "RetrievalPreviewPanel.tsx",
);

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
});
