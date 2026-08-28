import { Client } from "pg";
import { test, expect, resolveDatabaseUrl, API_BASE_URL } from "../fixtures";
import { fetchDatabaseIdentity } from "../lib/databaseIdentity";

// TASK-0006 (P2-033). `global-setup.ts` already refuses to START the suite
// when this run's database instance and the API's disagree — proven live
// (not as a spec, since a refused preflight means no spec ever runs) in
// tests/invariants/test_e2e_environment_identity.py, which spawns a real
// `npx playwright test` against a deliberately wrong (but reachable,
// schema-shaped) database and asserts the refusal.
//
// What a RUNNING spec can usefully check is drift DURING a run: nothing
// stops the API process from being restarted against a different database
// mid-suite (a `docker compose up -d --build app` from another terminal,
// say). This spec re-proves the same identity match the preflight already
// established, at spec-run time rather than only at suite-start time —
// belt and suspenders, not a duplicate of the preflight's own job.
test("this suite's database instance still matches the API's at spec-run time", async () => {
  const { url, level } = resolveDatabaseUrl();
  const client = new Client({ connectionString: url });
  await client.connect();
  let suiteIdentity: string;
  try {
    suiteIdentity = await fetchDatabaseIdentity(client);
  } finally {
    await client.end();
  }

  const response = await fetch(`${API_BASE_URL}/ready`);
  const body = (await response.json()) as { status?: string; database_identity?: string };

  expect(
    body.database_identity,
    `GET ${API_BASE_URL}/ready did not report a database_identity (status=${body.status}) — the ` +
      "API cannot currently prove which database instance it is serving from.",
  ).toBeTruthy();

  expect(
    body.database_identity,
    `this suite's database identity (${suiteIdentity}, DSN resolved via ${level}) no longer ` +
      `matches the API's (${body.database_identity}) — the API appears to have been pointed at a ` +
      "different database instance since this run's preflight passed.",
  ).toBe(suiteIdentity);
});
