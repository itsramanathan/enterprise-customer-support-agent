import fs from "node:fs";
import os from "node:os";
import path from "node:path";

// The ONE place a Playwright module may decide where its screenshots go
// (tests/invariants/test_e2e_screenshot_dir_outside_repo.py refuses any other shape).
//
// Resolution order:
//   1. `overrideEnvVar`, when a spec names one (knowledge-durable-jobs keeps
//      E2E_SCREENSHOT_DIR_DURABLE_JOBS so its restart-proof evidence can be routed apart);
//   2. E2E_SCREENSHOT_DIR — what the gate's environment / repo-root .env points at this
//      run's evidence directory, used AS-IS so every spec writes into the one place the
//      operator chose;
//   3. path.join(os.tmpdir(), "esa-e2e-screenshots", specName) — the platform temp directory:
//      exists and is writable on every host (macOS, the Linux CI runner, Windows) and is
//      outside the repository by construction, so a bare `npx playwright test` never dirties
//      the tree the harness reports `tree_clean` for.
//
// An EMPTY value counts as unset. With `??` an `E2E_SCREENSHOT_DIR=` line would resolve to
// "" — a RELATIVE path, i.e. inside e2e/ — and mkdirSync("") throws at import. The invariant's
// behavioural test relies on this too: playwright.config.ts loads ../.env with override:false,
// so setting the variable to "" is the only way a caller can defeat a developer's .env value.
export function resolveScreenshotDir(specName: string, overrideEnvVar?: string): string {
  const fromOverride = overrideEnvVar ? nonEmpty(process.env[overrideEnvVar]) : undefined;
  const dir =
    fromOverride ??
    nonEmpty(process.env.E2E_SCREENSHOT_DIR) ??
    path.join(os.tmpdir(), "esa-e2e-screenshots", specName);
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

function nonEmpty(value: string | undefined): string | undefined {
  return value !== undefined && value.trim() !== "" ? value : undefined;
}
