import { CreateSourceInput, UpdateSourceInput } from "./api-client";
import { CrawlConfig } from "./types";

/**
 * Client-side validation mirroring the 422 rules in
 * src/enterprise_support_agent/knowledge/crawl_config.py::parse_crawl_config exactly (§16.1's
 * frozen surface). `lib/knowledge-form.ts` is this module's precedent — same shape: the SERVER
 * remains the authority, this only fails fast so a builder doesn't wait on a round trip for a
 * mistake the client can already see.
 *
 * `max_pages` is a deliberate exception: its upper bound is `settings.knowledge_crawl_max_pages`,
 * an operator-configured setting this module never imports (§16.1: "No `Settings` import" —
 * `crawl_config.py`'s own rule, mirrored here). A client that hard-codes a cap risks refusing a
 * value the deployed server would accept — the exact "client bound narrower than the server's"
 * finding TASK-0016.4's brief calls out for `max_depth`/`schedule_hours`. So this module enforces
 * only the universal floor (>= 1) on `max_pages`; the ceiling stays the server's 422 to enforce.
 */
export const CRAWL_SEED_URLS_MIN = 1;
export const CRAWL_SEED_URLS_MAX = 20;
export const CRAWL_SITEMAP_URLS_MAX = 5;
export const CRAWL_MAX_DEPTH_MIN = 0;
export const CRAWL_MAX_DEPTH_MAX = 5;
export const CRAWL_SCHEDULE_HOURS_VALUES = [24, 168] as const;

export interface CrawlFormValues {
  seedUrlsText: string;
  sitemapUrlsText: string;
  pathAllowText: string;
  pathDenyText: string;
  maxPages: number;
  maxDepth: number;
  scheduleEnabled: boolean;
  scheduleHours: 24 | 168;
}

/** One URL (or path rule) per line, blank lines dropped, each entry trimmed. */
export function parseUrlLines(raw: string): string[] {
  return raw
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

/**
 * The host of a URL, lower-cased, or `null` for an entry that doesn't parse as a URL at all —
 * this module runs no second URL-admission opinion (§16.1: "One URL authority" is
 * `knowledge/url/canonical.py`/`address_policy.py`, both server-side and neither importable
 * from a browser bundle), so this is only good enough to compute the `allowed_domains` display
 * default, never a substitute for the server's canonicalisation/admission.
 */
function hostOf(url: string): string | null {
  try {
    return new URL(url).host.toLowerCase();
  } catch {
    return null;
  }
}

/**
 * `allowed_domains` defaults to the seed hosts (§16.1/§4b) — computed here so the form can
 * SHOW that default rather than leaving the field looking empty. Order-stable de-duplication,
 * same rule the server's own default applies (`crawl_config.py::parse_crawl_config`).
 */
export function defaultAllowedDomains(seedUrls: string[]): string[] {
  const hosts = seedUrls.map(hostOf).filter((host): host is string => host !== null);
  return Array.from(new Set(hosts));
}

/**
 * Returns the first validation problem found, or `null` when the form is well-formed enough to
 * submit. Mirrors `parse_crawl_config`'s bounds (not its full URL admission — that stays a
 * server-only 422, see `hostOf`'s docstring above), so a builder gets fast feedback for the
 * mistakes this module CAN see without duplicating TASK-0014's URL authority.
 */
export function validateCrawlForm(values: CrawlFormValues): string | null {
  const seedUrls = parseUrlLines(values.seedUrlsText);
  if (seedUrls.length < CRAWL_SEED_URLS_MIN) {
    return "At least one seed URL is required.";
  }
  if (seedUrls.length > CRAWL_SEED_URLS_MAX) {
    return `At most ${CRAWL_SEED_URLS_MAX} seed URLs are allowed.`;
  }
  for (const url of seedUrls) {
    if (hostOf(url) === null) {
      return `"${url}" is not a usable http(s) URL.`;
    }
  }

  const sitemapUrls = parseUrlLines(values.sitemapUrlsText);
  if (sitemapUrls.length > CRAWL_SITEMAP_URLS_MAX) {
    return `At most ${CRAWL_SITEMAP_URLS_MAX} sitemap URLs are allowed.`;
  }
  for (const url of sitemapUrls) {
    if (hostOf(url) === null) {
      return `"${url}" is not a usable http(s) URL.`;
    }
  }

  if (!Number.isInteger(values.maxPages) || values.maxPages < 1) {
    return "Max pages must be at least 1.";
  }

  if (
    !Number.isInteger(values.maxDepth) ||
    values.maxDepth < CRAWL_MAX_DEPTH_MIN ||
    values.maxDepth > CRAWL_MAX_DEPTH_MAX
  ) {
    return `Max depth must be between ${CRAWL_MAX_DEPTH_MIN} and ${CRAWL_MAX_DEPTH_MAX}.`;
  }

  if (!(CRAWL_SCHEDULE_HOURS_VALUES as readonly number[]).includes(values.scheduleHours)) {
    return "Sync frequency must be daily (24h) or weekly (168h).";
  }

  return null;
}

/**
 * Assembles the wire `CrawlConfig` (§4c's exact shape) from form state. `allowed_domains`
 * defaults to the seed hosts when the operator never touched that field — represented here as
 * "no separate allowed_domains input in this form", matching the brief's "the form shows that
 * default rather than an empty box" by always deriving it from the seeds.
 *
 * `allowed_ports` has no UI control in this slice (out of TASK-0016.4's "What to build" list)
 * and defaults to the server's own empty-list default.
 *
 * There is no `respect_robots` field anywhere in this module — robots is unconditionally
 * respected (§14.7/§14.9) and a body carrying it is refused, not ignored (§16.1).
 */
function buildCrawlConfig(values: CrawlFormValues): CrawlConfig {
  const seedUrls = parseUrlLines(values.seedUrlsText);
  return {
    seed_urls: seedUrls,
    sitemap_urls: parseUrlLines(values.sitemapUrlsText),
    allowed_domains: defaultAllowedDomains(seedUrls),
    path_rules: {
      allow: parseUrlLines(values.pathAllowText),
      deny: parseUrlLines(values.pathDenyText),
    },
    max_pages: values.maxPages,
    max_depth: values.maxDepth,
    allowed_ports: [],
    schedule_enabled: values.scheduleEnabled,
    schedule_hours: values.scheduleHours,
  };
}

/**
 * §16.1/§0 item 4: a url source's `crawl_config` MUST ride in the SAME create request as its
 * `source_type` — the 0011 pairing constraint makes a create-then-update sequence fail at the
 * database. This is the single call site that builds that combined payload.
 */
export function buildCreateUrlSourcePayload(
  title: string,
  values: CrawlFormValues,
  reason?: string,
): CreateSourceInput {
  return {
    source_type: "url",
    title: title.trim(),
    crawl_config: buildCrawlConfig(values),
    ...(reason ? { reason } : {}),
  };
}

/**
 * §16.2: the crawl_config-only edit — creates NO version, touches NO active_version_id (plan
 * §8.1: affects the NEXT sync only). Never combined with `title`/`content`/`qa` here; a title
 * edit for a url source is a separate call, same as text/qa's title-only path in
 * `knowledge-form.ts`.
 */
export function buildUpdateCrawlConfigPayload(
  values: CrawlFormValues,
  reason?: string,
): UpdateSourceInput {
  return {
    crawl_config: buildCrawlConfig(values),
    ...(reason ? { reason } : {}),
  };
}
