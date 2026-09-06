import { createHash } from "node:crypto";
import { test, expect, request, type Page } from "@playwright/test";
import { Client } from "pg";

// The single module allowed to drive the agent-creation UI
// (tests/invariants/test_e2e_fixture_disposal.py). Every spec that needs an agent asks THIS
// fixture for one and lets it handle disposal — that is what closes the defect described in
// fixture-disposal.spec.ts: 2002 leaked agents at the Phase 2 handoff, from two creation paths
// (the old shared `createAgent` helper, and an inline creation in config-versioning.spec.ts)
// that nothing ever cleaned up after.

// Seeded fixture ids from src/enterprise_support_agent/api/seed.py. Fix 11: this is now the
// SINGLE owner of the seed constants — tests/helpers.ts used to keep its own copy
// (SEEDED_AGENT_ID/SEEDED_AGENT_NAME/OTHER_AGENT_ID) that this file duplicated privately for
// its own PROTECTED_AGENT_IDS use; two copies of the same three ids is how a rename in one
// place quietly stops matching the other. helpers.ts now re-exports these instead of defining
// its own. Teardown must be structurally incapable of deleting them — they anchor the whole
// suite's workspace/tenancy assumptions — so they are named here, in the one file that issues
// DELETEs, and filtered out both in memory and in the SQL itself.
export const SEEDS = {
  demoAgent: { id: "00000000-0000-0000-0000-000000000002", name: "Demo Agent" },
  otherAgent: { id: "00000000-0000-0000-0000-000000000004", name: "Other Agent" },
} as const;

// The demo user (seed.py) `SeededIdentityProvider` authenticates by email only — `secret` is
// accepted but ignored. helpers.ts's `signIn` uses this to drive the real login FORM; the
// `requiresSeed` check below uses it to sign in through a plain API call, independent of
// whatever the test body's own `signIn(page)` does (and possibly before it, since a declared
// seed must be verified BEFORE the test body runs).
export const DEMO_USER_EMAIL = "demo@acme.com";

const PROTECTED_AGENT_IDS: readonly string[] = [SEEDS.demoAgent.id, SEEDS.otherAgent.id];

// Fix 11 — per-run namespace (docs/harness-fixes/11-browser-state-ownership.md). gate.py sets
// E2E_RUN_ID explicitly when it launches Playwright, so its own recorded conditions and this
// namespace agree on what run created a row; run directly (`npx playwright test`, no gate),
// each worker process falls back to its own random 8-hex id at import time. Every agent the
// `agents` fixture creates is named `e2e-${RUN_ID}-<local>` — see `AgentOwner.name` below —
// so a global sweep (global-teardown.ts) can tell "this run's rows" from a concurrent run's
// (or a PAST, interrupted run's) rows apart, by a literal, greppable prefix, not by anything
// tracked only in memory.
function randomRunId(): string {
  let hex = "";
  for (let i = 0; i < 8; i++) {
    hex += Math.floor(Math.random() * 16).toString(16);
  }
  return hex;
}

export const RUN_ID = process.env.E2E_RUN_ID ?? randomRunId();

// docker-compose.yml publishes the postgres service as `${POSTGRES_PORT:-5432}:5432`, so the
// host port is whatever POSTGRES_PORT said when the stack came up — 55432 on this machine,
// where an unrelated local Postgres already owns 5432 and has no `support_agent` role. The
// default below follows that SAME variable rather than hardcoding 5432, so a developer who
// moves the published port does not additionally have to discover that a second, differently
// named variable governs whether e2e teardown can delete anything. E2E_DATABASE_URL and
// DATABASE_URL still override the whole DSN.
const POSTGRES_PORT = process.env.POSTGRES_PORT ?? "5432";
const DEFAULT_DATABASE_URL = `postgresql://support_agent:support_agent_dev_only@localhost:${POSTGRES_PORT}/support_agent`;

// TASK-0006 (P2-033) — the precedence itself is unchanged (documented
// workflows depend on it, per gate.py's docstring on Settings), but it is
// now NAMED: `resolveDatabaseUrl()` returns which level actually produced
// the DSN, so global-setup.ts's preflight can print it and a developer
// debugging a mismatch does not have to reverse-engineer which of four
// env vars won. `E2E_DATABASE_URL` is what gate.py now hands off
// explicitly (tools/harness/gate.py `run_browser_qa`) — a gate-launched
// run always resolves at this level, never re-deriving from
// POSTGRES_PORT/DATABASE_URL itself.
export type DatabaseUrlLevel = "E2E_DATABASE_URL" | "DATABASE_URL" | "POSTGRES_PORT-derived" | "compose default";

export interface ResolvedDatabaseUrl {
  url: string;
  level: DatabaseUrlLevel;
}

export function resolveDatabaseUrl(): ResolvedDatabaseUrl {
  if (process.env.E2E_DATABASE_URL) {
    return { url: process.env.E2E_DATABASE_URL, level: "E2E_DATABASE_URL" };
  }
  if (process.env.DATABASE_URL) {
    return { url: process.env.DATABASE_URL, level: "DATABASE_URL" };
  }
  if (process.env.POSTGRES_PORT) {
    return { url: DEFAULT_DATABASE_URL, level: "POSTGRES_PORT-derived" };
  }
  return { url: DEFAULT_DATABASE_URL, level: "compose default" };
}

export function databaseUrl(): string {
  return resolveDatabaseUrl().url;
}

// Same algorithm as Settings.database_fingerprint (fix 08,
// src/enterprise_support_agent/api/config.py): host:port/dbname plus the
// first 8 hex characters of sha256(dsn) — never the DSN itself, which
// carries a password and must not land in a log or a committed evidence
// block. Used by global-setup.ts's preflight log line.
export function databaseFingerprint(): string {
  const dsn = databaseUrl();
  const url = new URL(dsn);
  const digest = createHash("sha256").update(dsn).digest("hex").slice(0, 8);
  return `${url.hostname}:${url.port}${url.pathname}#${digest}`;
}

// Creates a fresh agent via the real UI (POST /workspaces/{id}/agents under the hood) and
// returns its id and detail-page href. New agents always start in "draft" status with no
// published version (backend default; api/routes/v1.py's create_agent never accepts a target
// status). Caller must already be signed in. Assumes the current page can navigate; navigates
// to /agents itself. (Moved here from tests/helpers.ts — this is now the only place in the
// repo allowed to touch these selectors; see CREATION_MARKERS in
// tests/invariants/test_e2e_fixture_disposal.py.)
// Exported for global-teardown.ts's knowledge prune ([P-E2E]), which scopes
// its hard delete to this one workspace by id, never by name.
export const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";
export const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";

// Ask the API which agent this name belongs to, rather than reading an id off a
// rendered card.
//
// The card-reading version is what leaked: the id existed only if the card could
// be found, so when the list began paginating oldest-first and a just-created
// agent landed on the last page, the lookup timed out and the throw happened
// BEFORE the caller recorded anything. Every such failure orphaned the row it
// had just made — a suite run went 8 failed / 3 passed and grew the table
// 50 -> 58.
//
// Watching for the create POST in the browser does not work either: creation
// goes through the Next.js server, so the browser never sees a request to
// /api/v1/..., and a `waitForResponse` on it simply times out (learned the
// hard way, one full suite run).
//
// The row exists the moment the server has it, so ownership is established from
// the server's own view of the world. Page 1 is newest-first, so a
// just-created agent is on it by construction.
async function findAgentIdByName(page: Page, agentName: string): Promise<string> {
  const api = await request.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
  try {
    // Poll: the click returns as soon as the browser has navigated, which can
    // be marginally before the row is visible to a separate API connection.
    // A single immediate read loses that race (observed: "not among the 10
    // newest" while the row was mid-flight).
    const deadline = Date.now() + LOOKUP_TIMEOUT_MS;
    let lastSeen = 0;
    for (;;) {
      const response = await api.get(
        `/api/v1/workspaces/${WORKSPACE_ID}/agents?limit=${LOOKUP_PAGE_SIZE}`,
      );
      if (!response.ok()) {
        throw new Error(
          `Looking up "${agentName}" returned ${response.status()} from the agents API.`,
        );
      }
      const body = (await response.json()) as { agents: Array<{ id: string; name: string }> };
      lastSeen = body.agents.length;
      const match = body.agents.find((agent) => agent.name === agentName);
      if (match) return match.id;
      if (Date.now() > deadline) {
        throw new Error(
          `Created agent "${agentName}" never appeared among the ${lastSeen} newest agents ` +
            `within ${LOOKUP_TIMEOUT_MS}ms. Either creation failed, or the paginated list is no ` +
            "longer newest-first — the latter would silently reintroduce the leak this fixture " +
            "exists to prevent.",
        );
      }
      await page.waitForTimeout(LOOKUP_POLL_MS);
    }
  } finally {
    await api.dispose();
  }
}

const LOOKUP_TIMEOUT_MS = 10_000;
const LOOKUP_POLL_MS = 250;

// Wide enough to absorb agents other parallel workers create between this
// worker's click and its lookup, without being an unbounded read.
//
// KNOWN ASSUMPTION, sized for this repo's actual concurrency: playwright.config.ts
// sets no explicit `workers`, so Playwright defaults to a CPU-core count. If
// enough agents were created concurrently to push a worker's own agent past the
// newest-50 window before its poll caught up, `findAgentIdByName` would throw
// before `onCreated` fires and the row would leak — the same species of defect
// this fixture exists to close, at a threshold far above what this suite
// reaches. Raise this number, or narrow the lookup, before running at
// genuinely large worker counts.
const LOOKUP_PAGE_SIZE = 50;

async function createAgentThroughUI(
  page: Page,
  namePrefix: string,
  onCreated: (id: string) => void,
): Promise<{ id: string; href: string }> {
  await page.goto("/agents");
  const agentName = `${namePrefix} ${Date.now()}-${Math.floor(Math.random() * 1e6)}`;

  await page.getByLabel("New agent name").fill(agentName);
  await page.getByRole("button", { name: "Create agent" }).click();

  // Establish ownership FIRST, before any assertion that could throw.
  const id = await findAgentIdByName(page, agentName);
  onCreated(id);

  const href = `/agents/${id}`;
  await expect(
    page.locator(`a.agent-card[href="${href}"]`),
    `agent "${agentName}" exists (id ${id}) but its card is not on the page the dashboard ` +
      "lands on — it is owned and will be disposed of, but the list is not showing new work",
  ).toBeVisible();

  return { id, href };
}

class AgentOwner {
  private readonly ownedIds: string[] = [];

  constructor(
    private readonly page: Page,
    readonly runId: string,
  ) {}

  // Fix 11: the run-namespace prefix in one place. Specs pass only a short
  // semantic LOCAL name ("QA layout", "QA dirty-state", ...) — never a full
  // literal agent name — so `e2e-${RUN_ID}-` is impossible to omit or
  // misspell at a create site (tests/invariants/test_e2e_fixture_disposal.py's
  // `test_no_spec_hardcodes_a_run_namespaced_literal_name` guards this).
  name(local: string): string {
    return `e2e-${this.runId}-${local}`;
  }

  async create(local: string): Promise<{ id: string; href: string }> {
    // The callback records the id the instant the server confirms creation, so
    // a failure anywhere after that point still leaves the row owned and
    // disposable. Recording after the await returned is what leaked.
    return createAgentThroughUI(this.page, this.name(local), (id) => {
      this.ownedIds.push(id);
    });
  }

  ids(): readonly string[] {
    return this.ownedIds;
  }
}

// Fix 11 — declared seed dependence. A spec that reads a seeded row's
// current state (`SEEDS.demoAgent`/`SEEDS.otherAgent`) declares exactly
// what it expects via `test.use({ requiresSeed: [...] })`; this runs BEFORE
// the test body (an `auto` fixture) and fails there, naming the seed, the
// expected state, and the actual state, rather than failing somewhere
// inside the test with an error that does not obviously point at a
// drifted seed.
export interface RequiredSeed {
  id: string;
  name?: string;
  status?: string;
}

// Exported so seed-dependence.spec.ts can assert its throw-and-message
// behavior directly (a unit test of the function the `_seedCheck` auto
// fixture wraps), rather than fighting Playwright's own pass/fail
// reporting for "a fixture threw before the test body ran, on purpose."
export async function checkRequiredSeeds(seeds: readonly RequiredSeed[]): Promise<void> {
  if (seeds.length === 0) return;

  // A direct Postgres read, not the tenancy-scoped API — deliberately, not
  // for convenience. A declared seed may live in a workspace the spec's own
  // signed-in identity is NOT a member of: cross-tenant.spec.ts's
  // OTHER_AGENT_ID is exactly this (seed.py never gives ANY user membership
  // in OTHER_WORKSPACE_ID — that absence IS the fixture the spec tests
  // against). The API's `require_membership` fail-closed behavior 404s a
  // real, undrifted seed the SAME way it 404s a genuinely deleted one — it
  // cannot tell "drifted" from "not visible to this identity" apart, which
  // is exactly the distinction this check exists to make. Test
  // infrastructure, not product code — the same posture `disposeOwnedAgents`
  // below already takes with its own direct connection. Also runs
  // independent of, and before, the test body's own `signIn(page)`.
  const client = new Client({ connectionString: databaseUrl() });
  try {
    await client.connect();
  } catch (err) {
    throw new Error(
      `requiresSeed check: could not connect to Postgres at ${databaseUrl()} to verify declared ` +
        `seed state. Underlying error: ${err}`,
    );
  }
  try {
    for (const seed of seeds) {
      const result = await client.query<{ name: string; status: string }>(
        "SELECT name, status FROM agents WHERE id = $1",
        [seed.id],
      );
      if (result.rowCount === 0) {
        throw new Error(
          `requiresSeed: seed agent ${seed.id} (declared via test.use({ requiresSeed })) does not ` +
            "exist — the seed this spec depends on is missing or its id has drifted.",
        );
      }
      const row = result.rows[0];
      const mismatches: string[] = [];
      if (seed.name !== undefined && row.name !== seed.name) {
        mismatches.push(`name: expected "${seed.name}", found "${row.name}"`);
      }
      if (seed.status !== undefined && row.status !== seed.status) {
        mismatches.push(`status: expected "${seed.status}", found "${row.status}"`);
      }
      if (mismatches.length > 0) {
        throw new Error(
          `requiresSeed: seed agent ${seed.id} does not match this spec's declared expectation ` +
            `— ${mismatches.join("; ")}. The seed has drifted (renamed, republished, archived, ` +
            "deleted) since this spec was written.",
        );
      }
    }
  } finally {
    await client.end();
  }
}

// Deletes exactly the ids this fixture instance created (OWNED ids only — never a before/after
// diff of the table, since playwright.config.ts sets `fullyParallel: true` and a diff would
// sweep up another worker's in-flight agent). Fails loudly rather than silently no-op'ing: a
// teardown that swallows its own failure recreates the exact defect this fixture exists to
// close, just quietly.
async function disposeOwnedAgents(ownedIds: readonly string[]): Promise<void> {
  const idsToDelete = ownedIds.filter((id) => !PROTECTED_AGENT_IDS.includes(id));

  const skippedProtected = ownedIds.filter((id) => PROTECTED_AGENT_IDS.includes(id));
  if (skippedProtected.length > 0) {
    // This should never happen — createAgentThroughUI always creates a fresh row — but if it
    // ever did, silently deleting a seeded agent would be far worse than a loud warning.
    console.warn(
      `agents fixture: refusing to delete protected seeded agent id(s): ${skippedProtected.join(", ")}`,
    );
  }

  if (idsToDelete.length === 0) return;

  const client = new Client({ connectionString: databaseUrl() });
  try {
    await client.connect();
  } catch (err) {
    throw new Error(
      `agents fixture: could not connect to Postgres at ${databaseUrl()} to dispose of owned agents ` +
        `${idsToDelete.join(", ")}. The default DSN follows POSTGRES_PORT (the variable ` +
        "docker-compose.yml interpolates when publishing the port); set that, or override the " +
        `whole DSN with E2E_DATABASE_URL / DATABASE_URL. Underlying error: ${err}`,
    );
  }

  try {
    // Belt AND suspenders: PROTECTED_AGENT_IDS is excluded from idsToDelete above, and the
    // DELETE itself also excludes them via `<> ALL($2)`, so the protection holds even if the
    // in-memory filtering above were ever wrong.
    const result = await client.query("DELETE FROM agents WHERE id = ANY($1) AND id <> ALL($2)", [
      idsToDelete,
      PROTECTED_AGENT_IDS,
    ]);

    if (result.rowCount !== idsToDelete.length) {
      throw new Error(
        `agents fixture: expected to delete ${idsToDelete.length} agent(s) (${idsToDelete.join(", ")}) ` +
          `but the DELETE affected ${result.rowCount} row(s). A silent no-op here recreates the ` +
          "exact leak-accumulation defect this fixture exists to close.",
      );
    }
  } finally {
    await client.end();
  }
}

// `test.extend(...)` — Playwright's own base `test`, extended with the `agents` fixture below.
// Every spec that needs an agent imports THIS `test` (never `@playwright/test`'s directly), so
// disposal is fixture-scoped and still runs even when a test fails part-way through.
//
// `requiresSeed` is a per-spec OPTION (declared via `test.use({ requiresSeed: [...] })`, default
// empty) rather than a fixture a spec asks for — `_seedCheck` consumes it as an `auto` fixture,
// so the check runs before every test's body regardless of whether that test also uses `agents`.
const extendedTest = test.extend<{
  agents: AgentOwner;
  requiresSeed: RequiredSeed[];
  _seedCheck: void;
}>({
  requiresSeed: [[], { option: true }],
  _seedCheck: [
    async ({ requiresSeed }, use) => {
      await checkRequiredSeeds(requiresSeed);
      await use();
    },
    { auto: true },
  ],
  // eslint-disable-next-line no-empty-pattern
  agents: async ({ page }, use) => {
    const owner = new AgentOwner(page, RUN_ID);
    await use(owner);
    await disposeOwnedAgents(owner.ids());
  },
});

export { extendedTest as test, expect };
