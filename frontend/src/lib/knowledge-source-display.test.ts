import { describe, expect, it } from "vitest";
import {
  activeVersionIndicator,
  describeJobStatus,
  describeSourceStatus,
  isJobTerminal,
  needsTraining,
  shouldRefreshOnJobUpdate,
  sourceErrorText,
} from "./knowledge-source-display";
import { IngestionJob, KnowledgeSource } from "./types";

function makeSource(overrides: Partial<KnowledgeSource> = {}): KnowledgeSource {
  return {
    id: "s1",
    agent_id: "agent-1",
    source_type: "text",
    title: "Refund policy",
    status: "empty",
    active_version: null,
    latest_version: null,
    latest_job: null,
    disabled_at: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

describe("describeSourceStatus", () => {
  // §6: "Source.status is derived, never stored: disabled if disabled_at; active if
  // active_version_id; else failed if latest job failed; else staged if a version exists;
  // else empty." This module renders that already-derived status, it does not re-derive it.
  it("labels each status distinctly with a matching tone", () => {
    expect(describeSourceStatus("empty")).toEqual({ label: "Empty", tone: "neutral" });
    expect(describeSourceStatus("staged")).toEqual({ label: "Staged", tone: "info" });
    expect(describeSourceStatus("active")).toEqual({ label: "Active", tone: "success" });
    expect(describeSourceStatus("failed")).toEqual({ label: "Failed", tone: "danger" });
    expect(describeSourceStatus("disabled")).toEqual({ label: "Disabled", tone: "neutral" });
  });
});

describe("activeVersionIndicator", () => {
  it("says there is no active version yet when active_version is null", () => {
    expect(activeVersionIndicator(makeSource())).toBe("No active version yet");
  });

  it("shows the active version number and a short sha when active_version is set", () => {
    const source = makeSource({
      active_version: {
        id: "v1",
        version: 3,
        content_sha256: "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2",
        created_at: "2026-01-02T00:00:00Z",
      },
    });
    expect(activeVersionIndicator(source)).toBe("Active: v3 (a1b2c3d4)");
  });
});

describe("sourceErrorText", () => {
  it("is null when there is no latest job", () => {
    expect(sourceErrorText(makeSource())).toBeNull();
  });

  it("is null when the latest job did not fail", () => {
    const source = makeSource({
      latest_job: { id: "j1", status: "succeeded", error: null, finished_at: "2026-01-02T00:00:00Z" },
    });
    expect(sourceErrorText(source)).toBeNull();
  });

  it("surfaces the latest job's error text when the latest job failed", () => {
    const source = makeSource({
      latest_job: {
        id: "j1",
        status: "failed",
        error: "chunking produced zero chunks",
        finished_at: "2026-01-02T00:00:00Z",
      },
    });
    expect(sourceErrorText(source)).toBe("chunking produced zero chunks");
  });

  // §2: "each failure marking the job failed with a visible error" — a failed job is not
  // guaranteed a non-null error string by the type, but this helper must never crash on one.
  it("falls back to a generic message when a failed job has no error text", () => {
    const source = makeSource({
      latest_job: { id: "j1", status: "failed", error: null, finished_at: "2026-01-02T00:00:00Z" },
    });
    expect(sourceErrorText(source)).toBe("Training failed.");
  });
});

describe("needsTraining", () => {
  it("is false when there is no latest version at all", () => {
    expect(needsTraining(makeSource())).toBe(false);
  });

  it("is true when a version is staged but nothing is active yet", () => {
    const source = makeSource({
      latest_version: {
        id: "v1",
        version: 1,
        content_sha256: "hash1",
        status: "staged",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    expect(needsTraining(source)).toBe(true);
  });

  // Edit-then-preview-unchanged-until-retrain journey (phase2-contracts.md §10): the newest
  // version is not the active one until its own train succeeds.
  it("is true when the latest version differs from the active version", () => {
    const source = makeSource({
      active_version: { id: "v1", version: 1, content_sha256: "hash1", created_at: "2026-01-01T00:00:00Z" },
      latest_version: {
        id: "v2",
        version: 2,
        content_sha256: "hash2",
        status: "staged",
        created_at: "2026-01-02T00:00:00Z",
      },
    });
    expect(needsTraining(source)).toBe(true);
  });

  it("is false when the latest version IS the active version", () => {
    const source = makeSource({
      active_version: { id: "v1", version: 1, content_sha256: "hash1", created_at: "2026-01-01T00:00:00Z" },
      latest_version: {
        id: "v1",
        version: 1,
        content_sha256: "hash1",
        status: "active",
        created_at: "2026-01-01T00:00:00Z",
      },
    });
    expect(needsTraining(source)).toBe(false);
  });
});

// TASK-0010 (e): the worker-mode contract (docs/specs/phase2-contracts.md §11.1/§11.4) widens
// the terminal job-status set to include `superseded` — a queued job superseded by a newer
// train must never leave the card polling forever. This module exports the terminal
// predicate/set so SourceCard has a single source of truth instead of a component-local
// constant that can drift from the contract.
describe("isJobTerminal", () => {
  it("is terminal for succeeded, failed, and superseded", () => {
    expect(isJobTerminal("succeeded")).toBe(true);
    expect(isJobTerminal("failed")).toBe(true);
    expect(isJobTerminal("superseded")).toBe(true);
  });

  it("is not terminal for queued or running", () => {
    expect(isJobTerminal("queued")).toBe(false);
    expect(isJobTerminal("running")).toBe(false);
  });
});

describe("describeJobStatus", () => {
  // A superseded job is a normal outcome of a newer train winning a race, not a failure — the
  // label/tone must read as neutral, not danger, so it is never confused with a failed job.
  it("labels superseded as a neutral, non-error state", () => {
    expect(describeJobStatus("superseded")).toEqual({ label: "Superseded", tone: "neutral" });
  });

  it("does not change the lowercase wording of the other statuses (e2e specs match on it)", () => {
    expect(describeJobStatus("queued")).toEqual({ label: "queued", tone: "neutral" });
    expect(describeJobStatus("running")).toEqual({ label: "running", tone: "info" });
    expect(describeJobStatus("succeeded")).toEqual({ label: "succeeded", tone: "success" });
    expect(describeJobStatus("failed")).toEqual({ label: "failed", tone: "danger" });
  });
});

describe("shouldRefreshOnJobUpdate", () => {
  // Extracted pure decision for "on terminal -> refresh exactly once" (no component-test
  // tooling — jsdom/@testing-library are not in this project's devDependencies): the card
  // calls this on every job update (initial train response and each poll tick) and only the
  // first terminal observation of a given job id should trigger a refetch.
  function makeJob(overrides: Partial<IngestionJob> = {}): Pick<IngestionJob, "id" | "status"> {
    return { id: "job-1", status: "queued", ...overrides };
  }

  it("does not refresh while the job is still queued or running", () => {
    expect(shouldRefreshOnJobUpdate(makeJob({ status: "queued" }), null)).toBe(false);
    expect(shouldRefreshOnJobUpdate(makeJob({ status: "running" }), null)).toBe(false);
  });

  it("refreshes the first time a job is observed terminal", () => {
    expect(shouldRefreshOnJobUpdate(makeJob({ status: "succeeded" }), null)).toBe(true);
  });

  it("does not refresh again for a job id already refreshed", () => {
    expect(shouldRefreshOnJobUpdate(makeJob({ status: "succeeded" }), "job-1")).toBe(false);
  });

  it("still refreshes once for a different job id, even if a prior job was already refreshed", () => {
    expect(shouldRefreshOnJobUpdate(makeJob({ id: "job-2", status: "failed" }), "job-1")).toBe(true);
  });

  it("treats a superseded job as terminal for refresh purposes", () => {
    expect(shouldRefreshOnJobUpdate(makeJob({ status: "superseded" }), null)).toBe(true);
  });
});
