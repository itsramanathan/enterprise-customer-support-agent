import { Client } from "pg";
import { databaseUrl, RUN_ID, SEEDS, WORKSPACE_ID } from "./fixtures";
import { runCompose } from "./tests/helpers";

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

// Harness batch unit [P-E2E] — the SECOND leak class fix 11's namespace sweep
// above cannot reach. knowledge-files-steps.ts uploads under the SEEDED Demo
// Agent (`e2e file upload <RUN_ID>`, `e2e storage summary <RUN_ID>`): those
// rows are not in `e2e-<run>-*`, the product's DELETE route is a tombstone
// (contracts §1), and so every gate run left ~4 sources + finalized blob rows
// + objects on the `blobs` volume + `workspace_storage.used_bytes` behind,
// forever (755 rows / 2.6 MB before the manual prune of 2026-09-04).
//
// The prune is `python -m enterprise_support_agent.maintenance.prune_e2e`,
// run INSIDE the compose `app` container: it goes through the repository
// (one transaction across the version<->blob FK cycle) and the BlobStore
// port, and the `blobs` named volume is mounted only there — a host-side run
// could delete rows but never objects. `--workspace-id` narrows it to this
// suite's workspace; `--run-id` to THIS run's titles, never a blanket `e2e `.
//
// Only when `E2E_RUN_ID` is set (gate.py always sets it): a bare
// `npx playwright test` gives each worker process its own random RUN_ID, so
// this teardown process's id names no run's rows and the prune is a no-op.
export interface PruneResult {
  runId: string;
  skipped: boolean;
  summary: string;
  remaining: number;
}

const PRUNE_MODULE = "enterprise_support_agent.maintenance.prune_e2e";

async function countSourcesTitledWithRunId(runId: string): Promise<number> {
  const client = new Client({ connectionString: databaseUrl() });
  await client.connect();
  try {
    const result = await client.query<{ n: string }>(
      "SELECT count(*)::text AS n FROM knowledge_sources WHERE workspace_id = $1 AND right(title, length($2)) = $2",
      [WORKSPACE_ID, runId],
    );
    return Number(result.rows[0]?.n ?? "0");
  } finally {
    await client.end();
  }
}

export async function pruneRunKnowledge(runId: string | undefined = process.env.E2E_RUN_ID): Promise<PruneResult> {
  if (!runId) {
    return { runId: "", skipped: true, summary: "E2E_RUN_ID unset — nothing to prune", remaining: 0 };
  }
  let summary: string;
  try {
    summary = runCompose(["exec", "-T", "app", "python", "-m", PRUNE_MODULE, "--run-id", runId, "--workspace-id", WORKSPACE_ID]).trim();
  } catch (err) {
    const stderr = (err as { stderr?: string | Buffer }).stderr?.toString() ?? "";
    throw new Error(
      `e2e teardown: pruning run ${runId}'s knowledge sources failed — the rows this run created under ` +
        `the seeded Demo Agent (and their blob objects / storage accounting) are still there.\n\n` +
        `Command: docker compose exec -T app python -m ${PRUNE_MODULE} --run-id ${runId} --workspace-id ${WORKSPACE_ID}\n` +
        (stderr.includes("No module named")
          ? "The running app image predates the maintenance module — rebuild it with " +
            "`docker compose up -d --build app` and re-run the prune by hand with the command above.\n\n"
          : "") +
        (stderr.includes("is not running")
          ? "No `app` service in the compose project named after THIS checkout's directory — running " +
            "from a git worktree? compose derives the project name from the directory, so export " +
            "COMPOSE_PROJECT_NAME=<the running project, see `docker compose ls`> (never start a second " +
            "stack) and re-run.\n\n"
          : "") +
        `Underlying error: ${err}\n${stderr}`,
    );
  }
  // Verified through the SAME resolver the rest of this suite uses for the
  // database, not trusted from the module's own summary line: zero rows of
  // this run may remain under this workspace.
  const remaining = await countSourcesTitledWithRunId(runId);
  return { runId, skipped: false, summary, remaining };
}

export default async function globalTeardown(): Promise<void> {
  // [P-E2E] first: the seeded-agent rows this run created, through the
  // app's own repository + blob store; then fix 11's namespace sweep.
  const prune = await pruneRunKnowledge();
  if (prune.skipped) {
    console.log(`e2e teardown: knowledge prune skipped (${prune.summary})`);
  } else {
    console.log(`e2e teardown: ${prune.summary}`);
    if (prune.remaining > 0) {
      throw new Error(
        `e2e teardown: ${prune.remaining} knowledge source(s) titled with run ${prune.runId} remain under ` +
          `workspace ${WORKSPACE_ID} after the prune — the module reported "${prune.summary}"`,
      );
    }
    console.log(`e2e teardown: run ${prune.runId} left 0 knowledge sources behind under the seeded workspace`);
  }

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
