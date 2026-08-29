import { describe, expect, it } from "vitest";
import { titleFromFilename, validateFileForUpload } from "./knowledge-upload";

// Pure functions only (no jsdom in this project — see knowledge-source-display.ts:99-104), so
// a "File" here is a minimal stand-in carrying just the fields validateFileForUpload reads
// (`name`, `size`), not a real browser File instance.
function fakeFile(overrides: Partial<{ name: string; size: number }> = {}): { name: string; size: number } {
  return { name: "document.pdf", size: 1024, ...overrides };
}

describe("validateFileForUpload", () => {
  it("rejects a zero-byte file with reason empty", () => {
    const result = validateFileForUpload(fakeFile({ size: 0 }), 1024);
    expect(result).toEqual({ ok: false, reason: "empty" });
  });

  it("rejects a file larger than maxBytes with reason too_large", () => {
    const result = validateFileForUpload(fakeFile({ size: 1025 }), 1024);
    expect(result).toEqual({ ok: false, reason: "too_large" });
  });

  // Boundary, EXP-0007: a file exactly at the cap is accepted, not rejected.
  it("accepts a file exactly at maxBytes", () => {
    const result = validateFileForUpload(fakeFile({ size: 1024 }), 1024);
    expect(result).toEqual({ ok: true });
  });

  it("accepts a file one byte under maxBytes", () => {
    const result = validateFileForUpload(fakeFile({ size: 1023 }), 1024);
    expect(result).toEqual({ ok: true });
  });
});

describe("titleFromFilename", () => {
  it("strips the extension and trims", () => {
    expect(titleFromFilename("  Quarterly Report.pdf  ")).toBe("Quarterly Report");
  });

  it("strips only the last extension", () => {
    expect(titleFromFilename("archive.tar.gz")).toBe("archive.tar");
  });

  it("on a dotfile returns a non-empty title", () => {
    const result = titleFromFilename(".gitignore");
    expect(result.length).toBeGreaterThan(0);
  });

  it("on an extensionless name returns a non-empty title", () => {
    const result = titleFromFilename("README");
    expect(result).toBe("README");
  });
});
