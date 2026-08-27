import { createHash } from "node:crypto";
import { test, expect, request, type Page } from "@playwright/test";
import { Client } from "pg";

// The single module allowed to drive the agent-creation UI
// (tests/invariants/test_e2e_fixture_disposal.py). Every spec that needs an agent asks THIS
// fixture for one and lets it handle disposal — that is what closes the defect described in
// fixture-disposal.spec.ts: 2002 leaked agents at the Phase 2 handoff, from two creation paths
// (the old shared `createAgent` helper, and an inline creation in config-versioning.spec.ts)
// that nothing ever cleaned up after.

// Seeded fixture ids from src/enterprise_support_agent/api/seed.py (see tests/helpers.ts for
// the full provenance comment). Teardown must be structurally incapable of deleting these —
// they anchor the whole suite's workspace/tenancy assumptions — so they are named here, in the
// one file that issues DELETEs, and filtered out both in memory and in the SQL itself.
const SEEDED_AGENT_ID = "00000000-0000-0000-0000-000000000002"; // Demo Agent
const OTHER_AGENT_ID = "00000000-0000-0000-0000-000000000004"; // Other Agent
const PROTECTED_AGENT_IDS: readonly string[] = [SEEDED_AGENT_ID, OTHER_AGENT_ID];

// docker-compose.yml publishes the postgres service as `${POSTGRES_PORT:-5432}:5432`, so the
// host port is whatever POSTGRES_PORT said when the stack came up — 55432 on this machine,
// where an unrelated local Postgres already owns 5432 and has no `support_agent` role. The
// default below follows that SAME variable rather than hardcoding 5432, so a developer who
// moves the published port does not additionally have to discover that a second, differently
// named variable governs whether e2e teardown can delete anything. E2E_DATABASE_URL and
// DATABASE_URL still override the whole DSN.
const POSTGRES_PORT = process.env.POSTGRES_PORT ?? "5432";
const DEFAULT_DATABASE_URL = `postgresql://support_agent:support_agent_dev_only@localhost:${POSTGRES_PORT}/support_agent`;

export function databaseUrl(): string {
  return process.env.E2E_DATABASE_URL ?? process.env.DATABASE_URL ?? DEFAULT_DATABASE_URL;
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
const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";
const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";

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

  constructor(private readonly page: Page) {}

  async create(namePrefix: string): Promise<{ id: string; href: string }> {
    // The callback records the id the instant the server confirms creation, so
    // a failure anywhere after that point still leaves the row owned and
    // disposable. Recording after the await returned is what leaked.
    return createAgentThroughUI(this.page, namePrefix, (id) => {
      this.ownedIds.push(id);
    });
  }

  ids(): readonly string[] {
    return this.ownedIds;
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
const extendedTest = test.extend<{ agents: AgentOwner }>({
  // eslint-disable-next-line no-empty-pattern
  agents: async ({ page }, use) => {
    const owner = new AgentOwner(page);
    await use(owner);
    await disposeOwnedAgents(owner.ids());
  },
});

export { extendedTest as test, expect };
