import { describe, expect, it } from "vitest";
import { describeStorage, formatPercent, usedFraction } from "./storage-display";

describe("usedFraction", () => {
  it("returns 0.5 for 512 of 1024", () => {
    expect(usedFraction(512, 1024)).toBe(0.5);
  });

  it("clamps to 1 when used exceeds quota", () => {
    // over-quota is reachable (e.g. a reservation spike before reconciliation)
    expect(usedFraction(2048, 1024)).toBe(1);
  });

  it("returns 0 when quota is 0 rather than NaN or Infinity", () => {
    // division-by-zero guard
    expect(usedFraction(512, 0)).toBe(0);
  });

  it("returns 0 for a zero-byte workspace, not NaN", () => {
    expect(usedFraction(0, 1024)).toBe(0);
  });

  it("returns 0 for a NaN quota rather than NaN", () => {
    expect(usedFraction(512, NaN)).toBe(0);
  });

  it("returns 0 for an Infinity used_bytes rather than Infinity", () => {
    expect(usedFraction(Infinity, 1024)).toBe(0);
  });

  it("returns 0 for a negative used_bytes rather than a negative fraction", () => {
    expect(usedFraction(-500, 1024)).toBe(0);
  });

  it("returns 0 for a negative quota_bytes", () => {
    expect(usedFraction(512, -1024)).toBe(0);
  });
});

describe("describeStorage", () => {
  it("labels finalized_bytes as stored files and used_bytes separately", () => {
    const result = describeStorage({ used_bytes: 1024, quota_bytes: 4096, finalized_bytes: 512 });
    expect(result.finalizedLabel).toMatch(/Stored files/);
    expect(result.usedLabel).toMatch(/Used \(including in-flight uploads\)/);
    expect(result.finalizedLabel).not.toBe(result.usedLabel);
  });

  it("reports used and quota with 1024-based units", () => {
    const result = describeStorage({ used_bytes: 1024, quota_bytes: 1048576, finalized_bytes: 0 });
    expect(result.usedLabel).toContain("1.0 KB");
    expect(result.usedLabel).toContain("1.0 MB");
  });

  it("labels quota_bytes 0 as unavailable rather than 0 B, and percent as unavailable", () => {
    const result = describeStorage({ used_bytes: 512, quota_bytes: 0, finalized_bytes: 0 });
    expect(result.usedLabel).toContain("unavailable");
    expect(result.percentLabel).toBe("unavailable");
  });

  it("never emits NaN or a negative byte figure for a non-finite or negative input", () => {
    const result = describeStorage({ used_bytes: NaN, quota_bytes: Infinity, finalized_bytes: -500 });
    expect(result.usedLabel).not.toMatch(/NaN/);
    expect(result.usedLabel).not.toMatch(/-\d/);
    expect(result.finalizedLabel).not.toMatch(/-\d/);
    expect(result.finalizedLabel).toContain("unavailable");
  });

  it("does not expose a dead quotaLabel field", () => {
    const result = describeStorage({ used_bytes: 1024, quota_bytes: 4096, finalized_bytes: 512 });
    expect(result).not.toHaveProperty("quotaLabel");
  });
});

describe("formatPercent", () => {
  it("renders 0.5 as 50%", () => {
    expect(formatPercent(0.5)).toBe("50%");
  });

  it("renders 0.006 as <1%, never 0%, for a non-empty workspace", () => {
    expect(formatPercent(0.006)).toBe("<1%");
  });

  it("renders NaN as unavailable, never NaN%", () => {
    expect(formatPercent(NaN)).toBe("unavailable");
  });

  it("renders a negative fraction as unavailable", () => {
    expect(formatPercent(-0.5)).toBe("unavailable");
  });

  it("renders Infinity as unavailable", () => {
    expect(formatPercent(Infinity)).toBe("unavailable");
  });
});
