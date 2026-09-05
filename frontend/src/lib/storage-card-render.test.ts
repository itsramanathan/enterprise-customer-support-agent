import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { WorkspaceStorageSummary } from "./types";

// CI wave 2 [CI-G] — the Settings › Storage card's fill bar must render as a function of the
// storage summary ALONE, so a browser assertion on it never has to depend on ambient database
// state. probe #2 (harness-gate run 33979660347) failed
// `knowledge-file-journey-steps.ts:429` (`.storage-bar__fill` toBeVisible) on a fresh CI
// database: the journey's own 4096-byte upload against a 1 GiB quota is a 0.00038% fill —
// sub-pixel on any track, so Chromium lays it out as a zero-size box and Playwright reports it
// "hidden". Locally it passed only because OTHER tests' leftover bytes (≥ 116 KB) happened to
// push the same fill over a pixel. `formatPercent` (storage-display.ts) already states the
// product rule — "a workspace that has stored something should never look empty" (it renders
// "<1%", never "0%") — and the fill must obey the same rule: a nonzero fraction carries the
// `storage-bar__fill--nonzero` modifier (globals.css gives it a minimum perceptible width); a
// zero fraction stays at exactly 0% with the track still present.
//
// Rendered with react-dom/server in this repo's node vitest environment (no jsdom): the page
// is an async server component, so `await SettingsStoragePage()` yields the element tree and
// `renderToStaticMarkup` gives the HTML the browser would receive. The server action the page
// reads is mocked — the component under test is the RENDERER, not the fetch.

const workspaceStorageMock = vi.fn<() => Promise<WorkspaceStorageSummary>>();

vi.mock("@/app/(dashboard)/agents/[agentId]/build/data-sources/actions", () => ({
  workspaceStorageAction: () => workspaceStorageMock(),
}));

const GIB = 1_073_741_824;

function summary(overrides: Partial<WorkspaceStorageSummary>): WorkspaceStorageSummary {
  return { used_bytes: 0, quota_bytes: GIB, finalized_bytes: 0, by_agent: [], ...overrides };
}

async function renderCard(s: WorkspaceStorageSummary): Promise<string> {
  workspaceStorageMock.mockResolvedValue(s);
  const { default: SettingsStoragePage } = await import(
    "@/app/(dashboard)/agents/[agentId]/settings/storage/page"
  );
  return renderToStaticMarkup(await SettingsStoragePage());
}

// The fill's opening tag, as rendered — its class list and inline style are the only two things
// the browser (and the e2e assertion) can observe about the fraction.
function fillTag(html: string): { classes: string[]; width: string } {
  const match = html.match(/<div class="(storage-bar__fill[^"]*)" style="([^"]*)"/);
  expect(match, `no .storage-bar__fill with an inline style in: ${html}`).not.toBeNull();
  const styleWidth = match![2].match(/width:\s*([^;]+)/);
  expect(styleWidth, `fill has no inline width in style="${match![2]}"`).not.toBeNull();
  return { classes: match![1].split(/\s+/), width: styleWidth![1].trim() };
}

beforeEach(() => {
  workspaceStorageMock.mockReset();
});

describe("Settings › Storage fill bar renders from the summary alone", () => {
  it("used_bytes 0: track present, fill present at exactly 0% with no nonzero modifier", async () => {
    const html = await renderCard(summary({ used_bytes: 0 }));
    expect(html).toContain('class="storage-bar__track"');
    const fill = fillTag(html);
    expect(fill.width).toBe("0%");
    expect(fill.classes).toContain("storage-bar__fill");
    expect(fill.classes).not.toContain("storage-bar__fill--nonzero");
  });

  it("a sub-pixel nonzero fraction (4096 B of 1 GiB) carries the nonzero modifier and its true width", async () => {
    const html = await renderCard(summary({ used_bytes: 4096 }));
    const fill = fillTag(html);
    expect(fill.classes).toContain("storage-bar__fill--nonzero");
    expect(parseFloat(fill.width)).toBeCloseTo((4096 / GIB) * 100, 12);
    expect(fill.width.endsWith("%")).toBe(true);
  });

  it("over quota clamps to 100% and is nonzero", async () => {
    const html = await renderCard(summary({ used_bytes: 2048, quota_bytes: 1024 }));
    const fill = fillTag(html);
    expect(fill.width).toBe("100%");
    expect(fill.classes).toContain("storage-bar__fill--nonzero");
  });

  it("quota_bytes 0 (unavailable) renders an empty bar, never a nonzero fill", async () => {
    const html = await renderCard(summary({ used_bytes: 512, quota_bytes: 0 }));
    const fill = fillTag(html);
    expect(fill.width).toBe("0%");
    expect(fill.classes).not.toContain("storage-bar__fill--nonzero");
  });
});
