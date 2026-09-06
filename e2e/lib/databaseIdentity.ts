import { createHash } from "node:crypto";
import type { Client } from "pg";

// TASK-0006 (P2-033) — the TypeScript mirror of
// `src/enterprise_support_agent/api/database_identity.py`. ONE module on
// this side (imported by both `global-setup.ts` and `fixtures.ts`, never
// re-implemented at either call site) so the SQL and the hashing cannot
// drift between the two the way `databaseUrl()`'s DSN-building already
// nearly did before fix 08 consolidated it. See that Python module's
// docstring for why `pg_control_system().system_identifier` +
// `current_database()` is the right pair to hash, and
// `tests/invariants/test_database_identity_parity.py` for the test that
// pins this file and that one together.
export const SYSTEM_IDENTIFIER_SQL = "SELECT system_identifier FROM pg_control_system()";
export const CURRENT_DATABASE_SQL = "SELECT current_database()";

const DIGEST_LENGTH = 16;

export function computeDatabaseIdentity(systemIdentifier: string | number, currentDatabase: string): string {
  const raw = `${systemIdentifier}:${currentDatabase}`;
  return createHash("sha256").update(raw).digest("hex").slice(0, DIGEST_LENGTH);
}

// Runs both queries over an ALREADY-CONNECTED client and returns the same
// value `PostgresIdentityProvider.identity()` (health.py) would compute
// for the same instance+database — never a fallback, since a caller that
// cannot compute this has nothing safe to refuse with EXCEPT a hard
// error, which this simply lets propagate (matches the Python side's
// "raises on any failure" contract).
export async function fetchDatabaseIdentity(client: Client): Promise<string> {
  const systemIdentifierResult = await client.query<{ system_identifier: string }>(SYSTEM_IDENTIFIER_SQL);
  const currentDatabaseResult = await client.query<{ current_database: string }>(CURRENT_DATABASE_SQL);
  const systemIdentifier = systemIdentifierResult.rows[0]?.system_identifier;
  const currentDatabase = currentDatabaseResult.rows[0]?.current_database;
  if (systemIdentifier === undefined || currentDatabase === undefined) {
    throw new Error(
      "fetchDatabaseIdentity: pg_control_system()/current_database() returned no row — cannot " +
        "compute an instance identity",
    );
  }
  return computeDatabaseIdentity(systemIdentifier, currentDatabase);
}
