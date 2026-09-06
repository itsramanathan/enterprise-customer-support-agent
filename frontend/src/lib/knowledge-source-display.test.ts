import { describe, expect, it } from "vitest";
import {
  activeVersionIndicator,
  describeBlobState,
  describeFileSource,
  describeJobStatus,
  describeScan,
  describeSourceStatus,
  describeSourceType,
  describeVersionRole,
  formatBytes,
  isJobTerminal,
  needsTraining,
  scanBadge,
  shouldRefreshOnJobUpdate,
  sourceErrorText,
} from "./knowledge-source-display";
import { BlobState, FileSourceSummary, IngestionJob, KnowledgeSource, ScanStatus } from "./types";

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
    file: null,
    disabled_at: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

function makeFile(overrides: Partial<FileSourceSummary> = {}): FileSourceSummary {
  return {
    name: "report.pdf",
    mime_type: "application/pdf",
    byte_size: 1_258_291, // ~1.2 MB
    scan_status: "pending",
    blob_state: "finalized",
    scan_engine: null,
    scan_signature_version: null,
    scanned_at: null,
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

// TASK-0013: SourceCard's type badge predated "file" (TASK-0011 §12.1) and used a two-way
// ternary that mislabelled a file source as "Q&A" — caught by opening the page in a browser
// with an uploaded file source (EXP-0002). Pinned here so a future source_type addition fails
// this test instead of silently mislabelling again.
describe("describeSourceType", () => {
  it("labels each source_type distinctly", () => {
    expect(describeSourceType("text")).toBe("Text");
    expect(describeSourceType("qa")).toBe("Q&A");
    expect(describeSourceType("file")).toBe("File");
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

// TASK-0011 (e), §12.1: `Source.file` is populated only for source_type "file". This module
// renders it as a single human-readable line; it does not decide WHETHER a source has a file
// block (that's the backend's `_serialize_file`) and it adds no component/UI — the upload UI
// and its rendering are TASK-0013.
describe("describeFileSource", () => {
  it("is null for a text source (file is null)", () => {
    expect(describeFileSource(makeSource({ source_type: "text", file: null }))).toBeNull();
  });

  it("is null for a qa source (file is null)", () => {
    expect(describeFileSource(makeSource({ source_type: "qa", file: null }))).toBeNull();
  });

  it("formats name, size, blob state, and pending scan status for a finalized file source", () => {
    const source = makeSource({
      source_type: "file",
      file: makeFile({ name: "report.pdf", byte_size: 1_258_291, scan_status: "pending", blob_state: "finalized" }),
    });
    expect(describeFileSource(source)).toBe("report.pdf · 1.2 MB · finalized · scan pending");
  });

  it("says 'scan clean' rather than 'scan pending' once scanned clean", () => {
    const source = makeSource({
      source_type: "file",
      file: makeFile({ scan_status: "clean" }),
    });
    expect(describeFileSource(source)).toContain("scan clean");
  });

  it("says 'scan flagged' for a flagged scan", () => {
    const source = makeSource({ source_type: "file", file: makeFile({ scan_status: "flagged" }) });
    expect(describeFileSource(source)).toContain("scan flagged");
  });

  it("says 'scan skipped' for a skipped scan", () => {
    const source = makeSource({ source_type: "file", file: makeFile({ scan_status: "skipped" }) });
    expect(describeFileSource(source)).toContain("scan skipped");
  });

  it("renders each non-finalized blob state distinctly (reconciler-visible states)", () => {
    expect(describeFileSource(makeSource({ source_type: "file", file: makeFile({ blob_state: "reserved" }) }))).toContain(
      "reserved",
    );
    expect(describeFileSource(makeSource({ source_type: "file", file: makeFile({ blob_state: "written" }) }))).toContain(
      "written",
    );
    expect(describeFileSource(makeSource({ source_type: "file", file: makeFile({ blob_state: "orphaned" }) }))).toContain(
      "orphaned",
    );
    expect(describeFileSource(makeSource({ source_type: "file", file: makeFile({ blob_state: "deleted" }) }))).toContain(
      "deleted",
    );
  });

  // Byte formatting boundaries — bytes < 1 KB stay in bytes, then KB, then MB, then GB. Uses
  // a fixed set of exact boundary values rather than a loose regex, so a formatting regression
  // (off-by-one power of 1024, wrong rounding) fails loudly.
  it("formats byte sizes across unit boundaries", () => {
    const describe = (byte_size: number) =>
      describeFileSource(makeSource({ source_type: "file", file: makeFile({ byte_size }) }));

    expect(describe(0)).toContain("0 B");
    expect(describe(1)).toContain("1 B");
    expect(describe(1023)).toContain("1023 B");
    expect(describe(1024)).toContain("1.0 KB");
    expect(describe(1_536)).toContain("1.5 KB");
    expect(describe(1_048_576)).toContain("1.0 MB");
    expect(describe(1_258_291)).toContain("1.2 MB");
    expect(describe(1_073_741_824)).toContain("1.0 GB");
  });
});

// TASK-0012 (f), §13.1: `Source.file` gains `scan_engine`, `scan_signature_version`,
// `scanned_at`. `describeScan` is exported now so TASK-0013's upload UI has a single, already
// vitest-pinned source of truth for the scan-engine/signature words — it does not format
// `scanned_at` (that's TASK-0013's date-formatting concern) and it does not decide when a scan
// is present (that's the backend's `_serialize_file`, null until a scan has actually run).
describe("describeScan", () => {
  const STATUSES: ScanStatus[] = ["pending", "clean", "flagged", "skipped"];
  const STATUS_WORD: Record<ScanStatus, string> = {
    pending: "scan pending",
    clean: "scan clean",
    flagged: "scan flagged",
    skipped: "scan skipped",
  };

  it("renders just the status word when engine and signature version are both absent", () => {
    for (const status of STATUSES) {
      expect(describeScan(makeFile({ scan_status: status, scan_engine: null, scan_signature_version: null }))).toBe(
        STATUS_WORD[status],
      );
    }
  });

  it("appends the engine name when present", () => {
    for (const status of STATUSES) {
      expect(
        describeScan(makeFile({ scan_status: status, scan_engine: "clamav", scan_signature_version: null })),
      ).toBe(`${STATUS_WORD[status]} · clamav`);
    }
  });

  it("appends the signature version (without an engine) when only the signature version is present", () => {
    for (const status of STATUSES) {
      expect(
        describeScan(makeFile({ scan_status: status, scan_engine: null, scan_signature_version: "1.2.3" })),
      ).toBe(`${STATUS_WORD[status]} (signatures 1.2.3)`);
    }
  });

  it("appends both the engine and the signature version when both are present", () => {
    for (const status of STATUSES) {
      expect(
        describeScan(makeFile({ scan_status: status, scan_engine: "clamav", scan_signature_version: "1.2.3" })),
      ).toBe(`${STATUS_WORD[status]} · clamav (signatures 1.2.3)`);
    }
  });
});

// TASK-0013 §17.2: the labelling rule — a source can hold two versions a reader cares about at
// once, and they are not interchangeable. This is the single source of truth for the exact
// wording; VersionPreview renders it verbatim and never invents its own heading text.
describe("describeVersionRole", () => {
  it('labels "latest" as "Latest (not yet live)"', () => {
    expect(describeVersionRole("latest")).toBe("Latest (not yet live)");
  });

  it('labels "active" as "Active (what the agent uses)"', () => {
    expect(describeVersionRole("active")).toBe("Active (what the agent uses)");
  });
});

// TASK-0013: an explicit Record<ScanStatus, {label, tone}> lookup (the pattern at :19-29),
// so a future scan_status addition fails a lookup instead of silently rendering an unreviewed
// raw enum value (the same rule BLOB_STATE_WORD documents above).
describe("scanBadge", () => {
  it("maps each of pending|clean|flagged|skipped to a distinct label and tone", () => {
    const statuses: ScanStatus[] = ["pending", "clean", "flagged", "skipped"];
    const results = statuses.map((status) => scanBadge(status));
    const labels = new Set(results.map((r) => r.label));
    const tones = new Set(results.map((r) => r.tone));
    expect(labels.size).toBe(4);
    // Tones may reuse the shared StatusTone vocabulary, but not collapse every status to one
    // tone (that would make the badge visually meaningless).
    expect(tones.size).toBeGreaterThan(1);
  });

  it('"flagged" has a danger tone', () => {
    expect(scanBadge("flagged").tone).toBe("danger");
  });
});

// TASK-0013: formatByteSize (:118) is currently private — .4's storage bar needs the same
// 1024-based formatting this module already pins for describeFileSource, so it is exported
// under the name `formatBytes` rather than duplicated.
// Review fix (post-0013.2): FileSourceRow.tsx rendered raw `file.blob_state` verbatim instead
// of going through a lookup, unlike every other enum this module renders (STATUS_DISPLAY,
// SCAN_BADGE, SOURCE_TYPE_WORD). Same rule: a future blob_state addition fails a lookup
// instead of silently rendering an unreviewed raw enum value.
describe("describeBlobState", () => {
  it("pins the word for each blob_state", () => {
    const cases: Record<BlobState, string> = {
      reserved: "reserved",
      written: "written",
      finalized: "finalized",
      orphaned: "orphaned",
      deleted: "deleted",
    };
    for (const [state, word] of Object.entries(cases) as [BlobState, string][]) {
      expect(describeBlobState(state)).toBe(word);
    }
  });
});

describe("formatBytes", () => {
  it("is exported and still 1024-based for the existing boundary cases", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1023)).toBe("1023 B");
    expect(formatBytes(1024)).toBe("1.0 KB");
    expect(formatBytes(1_536)).toBe("1.5 KB");
    expect(formatBytes(1_048_576)).toBe("1.0 MB");
    expect(formatBytes(1_073_741_824)).toBe("1.0 GB");
  });
});
