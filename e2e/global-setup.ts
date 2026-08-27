import { Client } from "pg";
import { databaseFingerprint, databaseUrl, RUN_ID } from "./fixtures";
import { reportOtherRunAgents } from "./global-teardown";

// Refuse to start rather than leak.
//
// The `agents` fixture deletes what it creates through a direct Postgres
// connection, and it throws if that connection fails. That is necessary but
// it is not enough: by the time teardown discovers the database is
// unreachable, the agent already exists and is already orphaned, so a
// misconfigured run leaks one row per test before reporting anything. That
// is how this suite accumulated 2002 agents in the first place — slowly,
// while looking fine.
//
// Checking reachability once, before the first spec runs, converts
// leak-then-complain into refuse-to-start.
export default async function globalSetup(): Promise<void> {
  const dsn = databaseUrl();
  const fingerprint = databaseFingerprint();
  const client = new Client({ connectionString: dsn });
  try {
    await client.connect();
    // Connecting is not sufficient on its own: host port 5432 on a developer
    // machine may hold an entirely different Postgres that accepts the
    // connection and knows nothing about this schema. Touch the table
    // teardown actually deletes from.
    await client.query("SELECT 1 FROM agents LIMIT 1");
    // fix 08: log the fingerprint, never the DSN (it carries a password) —
    // enough for a developer to confirm which database the suite is about
    // to run against.
    console.log(`e2e preflight: connected to ${fingerprint}`);
    console.log(`e2e preflight: this run's namespace is e2e-${RUN_ID}-*`);

    // Fix 11: print the same stale-agent report global-teardown.ts prints,
    // BEFORE this run's first spec creates anything — an interrupted PAST
    // run's leak is visible up front rather than only discovered by
    // whoever happens to run the sweep next.
    const otherRuns = await reportOtherRunAgents(RUN_ID);
    if (otherRuns.length > 0) {
      console.log(
        `e2e preflight: ${otherRuns.length} agent(s) from other run(s) already present ` +
          "(a concurrent run, or a past interrupted run — set E2E_SWEEP_STALE_HOURS=<n> to let " +
          "this run's own teardown sweep ones older than n hours): " +
          otherRuns.map((row) => `${row.name} (${row.created_at})`).join(", "),
      );
    }
  } catch (err) {
    throw new Error(
      `e2e preflight: cannot reach the agents table at ${fingerprint}.\n\n` +
        "Every spec in this suite creates agents and deletes them again on teardown; without a " +
        "working connection the run would leak a row per test and only report the failure " +
        "afterwards, so it is refused up front.\n\n" +
        "Fix: bring the compose stack up (`docker compose up -d`) and point the suite at it. " +
        "The default DSN follows POSTGRES_PORT (the variable docker-compose.yml interpolates " +
        "when publishing the port); set POSTGRES_PORT, or override the whole DSN with " +
        "E2E_DATABASE_URL / DATABASE_URL.\n\n" +
        `Underlying error: ${err}`,
    );
  } finally {
    await client.end().catch(() => undefined);
  }
}
