import { test, expect, type Page } from "@playwright/test";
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

// Creates a fresh agent via the real UI (POST /workspaces/{id}/agents under the hood) and
// returns its id and detail-page href. New agents always start in "draft" status with no
// published version (backend default; api/routes/v1.py's create_agent never accepts a target
// status). Caller must already be signed in. Assumes the current page can navigate; navigates
// to /agents itself. (Moved here from tests/helpers.ts — this is now the only place in the
// repo allowed to touch these selectors; see CREATION_MARKERS in
// tests/invariants/test_e2e_fixture_disposal.py.)
async function createAgentThroughUI(page: Page, namePrefix: string): Promise<{ id: string; href: string }> {
  await page.goto("/agents");
  const agentName = `${namePrefix} ${Date.now()}`;
  await page.getByLabel("New agent name").fill(agentName);
  await page.getByRole("button", { name: "Create agent" }).click();

  const link = page
    .locator("li", { has: page.locator(".agent-card__name", { hasText: agentName }) })
    .locator("a.agent-card");
  await expect(link).toBeVisible();
  const href = await link.getAttribute("href");
  if (!href) throw new Error(`Newly created agent "${agentName}" had no href.`);
  const id = href.split("/").filter(Boolean).pop();
  if (!id) throw new Error(`Could not extract agent id from href "${href}".`);
  return { id, href };
}

class AgentOwner {
  private readonly ownedIds: string[] = [];

  constructor(private readonly page: Page) {}

  async create(namePrefix: string): Promise<{ id: string; href: string }> {
    const created = await createAgentThroughUI(this.page, namePrefix);
    this.ownedIds.push(created.id);
    return created;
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
