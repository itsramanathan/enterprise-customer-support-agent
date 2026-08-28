import { describe, expect, it } from "vitest";
import {
  activeVersionIndicator,
  describeSourceStatus,
  needsTraining,
  sourceErrorText,
} from "./knowledge-source-display";
import { KnowledgeSource } from "./types";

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
