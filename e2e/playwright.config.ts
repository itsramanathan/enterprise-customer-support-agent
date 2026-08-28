import { config as loadEnv } from "dotenv";

// The repo-root .env is what docker-compose.yml interpolates ${POSTGRES_PORT:-5432} from when
// it publishes Postgres, so it is the single place that records which host port this machine's
// stack actually listens on. Loading it here means one file configures both the stack and the
// suite that talks to it — without this, `cd e2e && npx playwright test` (INV-QA-0002's proof
// command, run with a bare environment) cannot find the database and the preflight refuses.
// `override: false` keeps an explicitly exported variable winning over the file.
loadEnv({ path: "../.env", override: false });

import { defineConfig, devices } from "@playwright/test";

// Browser QA gate for the frontend. Runs against a docker-compose stack that must already be
// up (see .github/workflows/harness-gate.yml, or run `docker compose up -d --build` locally) —
// this config does not start the stack itself, since the stack has its own multi-service
// health-check dependency chain (postgres -> migrate -> app/frontend) that a webServer block
// can't express.
export default defineConfig({
  // Verifies the agents table is reachable before any spec creates a row it would
  // then be unable to delete — see global-setup.ts.
  globalSetup: "./global-setup.ts",
  // Fix 11: recovers whatever an interrupted run left behind in ITS OWN
  // namespace (per-test disposal already handles the normal case) — see
  // global-teardown.ts.
  globalTeardown: "./global-teardown.ts",
  testDir: "./tests",
  // TASK-0010 (g): this suite drives ONE shared live docker-compose stack, and
  // knowledge-durable-jobs.spec.ts's first test does `docker compose restart app` mid-run.
  // Parallel workers race that restart against every other spec's in-flight API calls —
  // observed as `socket hang up` in agents-pagination.spec.ts and a login bounce in the
  // keyboard test. The headed gate (tools/harness/gate.py's HEADED_ARGS) already pins
  // `--workers=1` for the same reason; `npx playwright test tests` (INV-QA-0002's own proof
  // command, and CI's headless run) must get the same serialization from the config itself
  // rather than relying on every future invocation to remember an extra flag.
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: [["html", { open: "never" }], ["list"]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3000",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
