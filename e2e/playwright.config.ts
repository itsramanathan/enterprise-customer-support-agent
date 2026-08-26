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
  testDir: "./tests",
  fullyParallel: true,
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
