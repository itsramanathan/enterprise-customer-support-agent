import { Client } from "pg";
import { API_BASE_URL, databaseFingerprint, resolveDatabaseUrl, RUN_ID } from "./fixtures";
import { reportOtherRunAgents } from "./global-teardown";
import { fetchDatabaseIdentity } from "./lib/databaseIdentity";

interface ReadyPayload {
  status?: string;
  database_identity?: string;
  [key: string]: unknown;
}

// TASK-0006 (P2-033) — the class-level fix. A working connection AND a
// present `agents` table (the checks above/below this) prove reachability
// and schema shape — they do NOT prove this is the SAME Postgres instance
// the API under test is actually serving from. Confirmed live: a second,
// reachable Postgres with a matching (if empty) `agents` table makes the
// checks above pass and the whole suite go green while never touching the
// API's real database — see tests/harness/test_gate_browser_env_handoff.py's
// module docstring for the reproduction. `pg_control_system().
// system_identifier` + `current_database()` (api/database_identity.py /
// e2e/lib/databaseIdentity.ts) identifies the actual server+database,
// independent of which host/port a caller used to reach it, so comparing
// it against what GET /ready reports closes the gap a connectivity check
// cannot.
async function refuseOnIdentityMismatch(client: Client, dsnLevel: string): Promise<void> {
  let suiteIdentity: string;
  try {
    suiteIdentity = await fetchDatabaseIdentity(client);
  } catch (err) {
    throw new Error(
      `e2e preflight: could not compute this run's own database identity (resolved via ` +
        `${dsnLevel}). Underlying error: ${err}`,
    );
  }

  const readyUrl = `${API_BASE_URL}/ready`;
  let response: Response;
  try {
    response = await fetch(readyUrl);
  } catch (err) {
    throw new Error(
      `e2e preflight: could not reach ${readyUrl} to verify the API is talking to the same ` +
        `database instance as this suite (identity ${suiteIdentity}, resolved via ${dsnLevel}). ` +
        `Underlying error: ${err}`,
    );
  }

  let body: ReadyPayload;
  try {
    body = (await response.json()) as ReadyPayload;
  } catch (err) {
    throw new Error(`e2e preflight: ${readyUrl} did not return valid JSON. Underlying error: ${err}`);
  }

  if (body.status !== "ready" && body.status !== "not_ready") {
    throw new Error(
      `e2e preflight: ${readyUrl} returned status=${response.status} body.status=${body.status ?? "<missing>"} ` +
        `— the API is not in a state this preflight can verify an identity against ` +
        `(this suite's own identity: ${suiteIdentity}, resolved via ${dsnLevel}).`,
    );
  }

  const apiIdentity = body.database_identity;
  if (!apiIdentity) {
    throw new Error(
      `e2e preflight: ${readyUrl} reported status=${body.status} with no database_identity — the ` +
        `API cannot currently prove which database instance it is serving from (this suite's own ` +
        `identity: ${suiteIdentity}, resolved via ${dsnLevel}).`,
    );
  }

  if (apiIdentity !== suiteIdentity) {
    throw new Error(
      `e2e preflight: REFUSED — this suite's database instance (identity ${suiteIdentity}, ` +
        `resolved via ${dsnLevel}) does not match the API's (identity ${apiIdentity}, from ` +
        `${readyUrl}). The suite and the API under test are pointed at DIFFERENT database ` +
        `instances — this is the P2-033 shape: a reachable, schema-shaped, WRONG target passes a ` +
        `connectivity check but is not the database anything under test actually uses. Point ` +
        `E2E_DATABASE_URL (or DATABASE_URL/POSTGRES_PORT) at the same instance the API is using ` +
        `and retry; never substitute a default.`,
    );
  }

  console.log(
    `e2e preflight: database identity ${suiteIdentity} matches the API's (resolved via ${dsnLevel})`,
  );
}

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
  const { url: dsn, level } = resolveDatabaseUrl();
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
    console.log(`e2e preflight: connected to ${fingerprint} (DSN resolved via ${level})`);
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

  // Fix P2-033 (TASK-0006) — reachability and schema shape, proven above,
  // are necessary but not sufficient (see refuseOnIdentityMismatch's own
  // comment). A separate connection: the identity check must be able to
  // run — and refuse cleanly — independent of whichever branch the
  // reachability check above took, and must not have its own errors
  // re-wrapped by that check's "cannot reach the agents table" message.
  const identityClient = new Client({ connectionString: dsn });
  await identityClient.connect();
  try {
    await refuseOnIdentityMismatch(identityClient, level);
  } finally {
    await identityClient.end().catch(() => undefined);
  }
}
