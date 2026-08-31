import { describe, expect, it } from "vitest";
import {
  buildCreateUrlSourcePayload,
  buildUpdateCrawlConfigPayload,
  CRAWL_MAX_DEPTH_MAX,
  CRAWL_SCHEDULE_HOURS_VALUES,
  CRAWL_SEED_URLS_MAX,
  CRAWL_SEED_URLS_MIN,
  CRAWL_SITEMAP_URLS_MAX,
  defaultAllowedDomains,
  parseUrlLines,
  validateCrawlForm,
  type CrawlFormValues,
} from "./knowledge-crawl-form";

// Client-side mirror of the 422 rules in src/enterprise_support_agent/knowledge/crawl_config.py
// (parse_crawl_config) — a courtesy for the person typing, never the authority. Every bound
// here is read off that module directly (§16.1's frozen surface), not guessed from prose.

function baseValues(overrides: Partial<CrawlFormValues> = {}): CrawlFormValues {
  return {
    seedUrlsText: "https://example.com/docs\nhttps://example.com/faq",
    sitemapUrlsText: "",
    pathAllowText: "",
    pathDenyText: "",
    maxPages: 50,
    maxDepth: 2,
    scheduleEnabled: false,
    scheduleHours: 24,
    ...overrides,
  };
}

describe("parseUrlLines", () => {
  it("drops blank lines and trims each URL", () => {
    expect(parseUrlLines("https://a.example.com/\n\n  https://b.example.com/  \n \n")).toEqual([
      "https://a.example.com/",
      "https://b.example.com/",
    ]);
  });

  it("returns an empty array for blank input", () => {
    expect(parseUrlLines("   \n\n  ")).toEqual([]);
  });
});

describe("defaultAllowedDomains", () => {
  it("equals the seed hosts, deduplicated", () => {
    expect(
      defaultAllowedDomains([
        "https://example.com/docs",
        "https://example.com/faq",
        "https://other.example.com/",
      ]),
    ).toEqual(["example.com", "other.example.com"]);
  });

  it("ignores an unparseable seed URL rather than throwing", () => {
    expect(defaultAllowedDomains(["not a url", "https://example.com/"])).toEqual(["example.com"]);
  });
});

describe("validateCrawlForm", () => {
  it("accepts well-formed values", () => {
    expect(validateCrawlForm(baseValues())).toBeNull();
  });

  it(`rejects fewer than ${CRAWL_SEED_URLS_MIN} seed URL`, () => {
    expect(validateCrawlForm(baseValues({ seedUrlsText: "" }))).not.toBeNull();
  });

  it(`rejects more than ${CRAWL_SEED_URLS_MAX} seed URLs`, () => {
    const many = Array.from({ length: CRAWL_SEED_URLS_MAX + 1 }, (_, i) => `https://example.com/${i}`).join(
      "\n",
    );
    expect(validateCrawlForm(baseValues({ seedUrlsText: many }))).not.toBeNull();
  });

  it(`accepts exactly ${CRAWL_SEED_URLS_MAX} seed URLs`, () => {
    const many = Array.from({ length: CRAWL_SEED_URLS_MAX }, (_, i) => `https://example.com/${i}`).join("\n");
    expect(validateCrawlForm(baseValues({ seedUrlsText: many }))).toBeNull();
  });

  it(`rejects more than ${CRAWL_SITEMAP_URLS_MAX} sitemap URLs`, () => {
    const many = Array.from({ length: CRAWL_SITEMAP_URLS_MAX + 1 }, (_, i) => `https://example.com/sm${i}.xml`).join(
      "\n",
    );
    expect(validateCrawlForm(baseValues({ sitemapUrlsText: many }))).not.toBeNull();
  });

  it(`accepts exactly ${CRAWL_SITEMAP_URLS_MAX} sitemap URLs`, () => {
    const many = Array.from({ length: CRAWL_SITEMAP_URLS_MAX }, (_, i) => `https://example.com/sm${i}.xml`).join(
      "\n",
    );
    expect(validateCrawlForm(baseValues({ sitemapUrlsText: many }))).toBeNull();
  });

  it("rejects max_pages below 1", () => {
    expect(validateCrawlForm(baseValues({ maxPages: 0 }))).not.toBeNull();
  });

  it("does NOT reject a large max_pages client-side — the cap is a server-only setting", () => {
    // §16.1: max_pages_cap arrives from Settings, which this pure module never imports.
    // A client refusing a legal cap value (e.g. an operator's cap is 2000) is the exact
    // "mismatched bound" finding the brief calls out — so this module enforces only the
    // universal floor (>= 1), never an upper bound it cannot know.
    expect(validateCrawlForm(baseValues({ maxPages: 1_000_000 }))).toBeNull();
  });

  it(`rejects max_depth above ${CRAWL_MAX_DEPTH_MAX}`, () => {
    expect(validateCrawlForm(baseValues({ maxDepth: CRAWL_MAX_DEPTH_MAX + 1 }))).not.toBeNull();
  });

  it(`accepts max_depth of exactly ${CRAWL_MAX_DEPTH_MAX}`, () => {
    expect(validateCrawlForm(baseValues({ maxDepth: CRAWL_MAX_DEPTH_MAX }))).toBeNull();
  });

  it("accepts max_depth of 0", () => {
    expect(validateCrawlForm(baseValues({ maxDepth: 0 }))).toBeNull();
  });

  it("rejects max_depth below 0", () => {
    expect(validateCrawlForm(baseValues({ maxDepth: -1 }))).not.toBeNull();
  });

  it.each(CRAWL_SCHEDULE_HOURS_VALUES)("accepts schedule_hours %d", (hours) => {
    expect(validateCrawlForm(baseValues({ scheduleHours: hours }))).toBeNull();
  });

  it("rejects a schedule_hours other than 24 or 168", () => {
    // Cast through unknown: the type itself is `24 | 168`, but a form field is user input and
    // this guards the runtime path a stricter type can't reach (e.g. a corrupted saved draft).
    expect(
      validateCrawlForm(baseValues({ scheduleHours: 48 as unknown as 24 | 168 })),
    ).not.toBeNull();
  });

  it("rejects a seed URL that is not a usable http(s) URL", () => {
    expect(validateCrawlForm(baseValues({ seedUrlsText: "not a url" }))).not.toBeNull();
  });
});

describe("buildCreateUrlSourcePayload", () => {
  it("builds a url source_type payload with the parsed crawl_config, defaulting allowed_domains to the seed hosts", () => {
    const payload = buildCreateUrlSourcePayload("Docs site", baseValues());
    expect(payload.source_type).toBe("url");
    expect(payload.title).toBe("Docs site");
    expect(payload.crawl_config).toEqual({
      seed_urls: ["https://example.com/docs", "https://example.com/faq"],
      sitemap_urls: [],
      allowed_domains: ["example.com"],
      path_rules: { allow: [], deny: [] },
      max_pages: 50,
      max_depth: 2,
      allowed_ports: [],
      schedule_enabled: false,
      schedule_hours: 24,
    });
  });

  it("parses path_rules from the allow/deny textareas", () => {
    const payload = buildCreateUrlSourcePayload(
      "Docs site",
      baseValues({ pathAllowText: "/docs\n/faq", pathDenyText: "/docs/draft" }),
    );
    expect(payload.crawl_config?.path_rules).toEqual({ allow: ["/docs", "/faq"], deny: ["/docs/draft"] });
  });

  it("includes reason only when provided", () => {
    const withReason = buildCreateUrlSourcePayload("Docs site", baseValues(), "seeding docs");
    expect(withReason.reason).toBe("seeding docs");
    const withoutReason = buildCreateUrlSourcePayload("Docs site", baseValues());
    expect(withoutReason.reason).toBeUndefined();
  });
});

describe("buildUpdateCrawlConfigPayload", () => {
  it("builds an update body carrying only crawl_config (never content/qa)", () => {
    const payload = buildUpdateCrawlConfigPayload(baseValues());
    expect(payload).toEqual({
      crawl_config: {
        seed_urls: ["https://example.com/docs", "https://example.com/faq"],
        sitemap_urls: [],
        allowed_domains: ["example.com"],
        path_rules: { allow: [], deny: [] },
        max_pages: 50,
        max_depth: 2,
        allowed_ports: [],
        schedule_enabled: false,
        schedule_hours: 24,
      },
    });
  });

  it("includes reason only when provided", () => {
    expect(buildUpdateCrawlConfigPayload(baseValues(), "widening the crawl").reason).toBe(
      "widening the crawl",
    );
  });
});
