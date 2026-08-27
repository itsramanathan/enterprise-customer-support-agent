import { Client } from "pg";
import { databaseUrl, RUN_ID, SEEDS } from "./fixtures";

// Fix 11 (docs/harness-fixes/11-browser-state-ownership.md) — process-level
// sweep, wired into playwright.config.ts's `globalTeardown`. The per-test
// `agents` fixture (fixtures.ts) already disposes of everything it created
// in the normal case, so this sweep's steady-state finding is "0 leaked" —
// it exists for the abnormal case: a killed Playwright process never
// reaches a spec fixture's own teardown, so whatever it created inside
// THIS run's namespace (`e2e-${RUN_ID}-%`) stays behind. Scoped strictly to
// this run's own namespace — never a blanket `e2e-%` — because
// playwright.config.ts sets `fullyParallel: true` and a concurrent run
// could have its own in-flight agents at the same moment.
const PROTECTED_AGENT_IDS: readonly string[] = [SEEDS.demoAgent.id, SEEDS.otherAgent.id];

export interface OtherRunAgent {
  name: string;
  created_at: string;
}

export interface SweepResult {
  runId: string;
  leaked: number;
  otherRuns: OtherRunAgent[];
  staleDeleted: number;
}

async function queryOtherRunAgents(client: Client, runId: string): Promise<OtherRunAgent[]> {
  const result = await client.query<OtherRunAgent>(
    "SELECT name, created_at FROM agents WHERE name LIKE 'e2e-%' AND name NOT LIKE $1 AND id <> ALL($2) ORDER BY created_at",
    [`e2e-${runId}-%`, PROTECTED_AGENT_IDS],
  );
  return result.rows;
}

// Read-only: reports (never deletes) `e2e-%` rows belonging to run ids
// other than `runId` — those may belong to a concurrent run in progress,
// or to a past run that was interrupted before ITS OWN sweep could run.
// Used both by this module's own sweep (to report alongside its delete)
// and by global-setup.ts (to print the same report before the next run's
// first spec creates anything, so an old leak is visible up front).
export async function reportOtherRunAgents(runId: string = RUN_ID): Promise<OtherRunAgent[]> {
  const client = new Client({ connectionString: databaseUrl() });
  await client.connect();
  try {
    return await queryOtherRunAgents(client, runId);
  } finally {
    await client.end();
  }
}

// Deletes every agent in THIS run's namespace (recovering whatever an
// interrupted run left behind — the normal-case count is 0, since
// per-test disposal already ran), then reports (and, only when
// E2E_SWEEP_STALE_HOURS is set, also deletes) `e2e-%` rows belonging to
// OTHER run ids older than that many hours. `runId` defaults to this
// process's own RUN_ID; the sweep test passes a dedicated one so it can't
// collide with whatever real run created it.
export async function sweepRunNamespace(runId: string = RUN_ID): Promise<SweepResult> {
  const client = new Client({ connectionString: databaseUrl() });
  await client.connect();
  try {
    const deleted = await client.query(
      "DELETE FROM agents WHERE name LIKE $1 AND id <> ALL($2)",
      [`e2e-${runId}-%`, PROTECTED_AGENT_IDS],
    );
    const leaked = deleted.rowCount ?? 0;

    let otherRuns = await queryOtherRunAgents(client, runId);
    let staleDeleted = 0;
    const staleHoursRaw = process.env.E2E_SWEEP_STALE_HOURS;
    if (staleHoursRaw) {
      const staleHours = Number(staleHoursRaw);
      const cutoff = new Date(Date.now() - staleHours * 3_600_000);
      const staleNames = otherRuns
        .filter((row) => new Date(row.created_at) < cutoff)
        .map((row) => row.name);
      if (staleNames.length > 0) {
        const staleDelete = await client.query(
          "DELETE FROM agents WHERE name = ANY($1) AND id <> ALL($2)",
          [staleNames, PROTECTED_AGENT_IDS],
        );
        staleDeleted = staleDelete.rowCount ?? 0;
        otherRuns = otherRuns.filter((row) => !staleNames.includes(row.name));
      }
    }

    return { runId, leaked, otherRuns, staleDeleted };
  } finally {
    await client.end();
  }
}

export default async function globalTeardown(): Promise<void> {
  const result = await sweepRunNamespace();

  if (result.leaked > 0) {
    // Loud on purpose: a non-zero count here means a spec fixture's own
    // teardown did NOT run for at least one agent — an interrupted run,
    // not the steady state.
    console.log(`e2e teardown: leak recovered ${result.leaked} agent(s) in run ${result.runId}`);
  } else {
    console.log(`e2e teardown: run ${result.runId} left nothing behind (0 leaked)`);
  }

  if (result.otherRuns.length > 0) {
    console.log(
      `e2e teardown: ${result.otherRuns.length} agent(s) from other run(s) still present ` +
        "(a concurrent run, or a past interrupted run — set E2E_SWEEP_STALE_HOURS=<n> to sweep " +
        "ones older than n hours): " +
        result.otherRuns.map((row) => `${row.name} (${row.created_at})`).join(", "),
    );
  }
  if (result.staleDeleted > 0) {
    console.log(
      `e2e teardown: swept ${result.staleDeleted} stale agent(s) from other run(s) ` +
        `(older than E2E_SWEEP_STALE_HOURS=${process.env.E2E_SWEEP_STALE_HOURS})`,
    );
  }
}
