import { describe, expect, it } from "vitest";
import {
  buildDownloadHref,
  buildUploadHref,
  isValidUuid,
  titleFromFilename,
  validateFileForUpload,
} from "./knowledge-upload";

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

describe("buildDownloadHref", () => {
  it("builds a same-origin relay URL carrying ws/agent/source/version", () => {
    const href = buildDownloadHref({
      workspaceId: "ws-1",
      agentId: "agent-1",
      sourceId: "source-1",
      versionId: "version-1",
    });
    expect(href).toBe("/api/knowledge/download?ws=ws-1&agent=agent-1&source=source-1&version=version-1");
  });

  it("percent-encodes ids that need it", () => {
    const href = buildDownloadHref({
      workspaceId: "ws 1",
      agentId: "agent&1",
      sourceId: "source-1",
      versionId: "version-1",
    });
    expect(href).toContain("ws=ws+1");
    expect(href).toContain("agent=agent%261");
  });
});

describe("isValidUuid", () => {
  it("accepts a lowercase UUID", () => {
    expect(isValidUuid("11111111-1111-4111-8111-111111111111")).toBe(true);
  });

  it("accepts an uppercase UUID", () => {
    expect(isValidUuid("11111111-1111-4111-8111-111111111111".toUpperCase())).toBe(true);
  });

  // Traversal payload from the review finding: must not be mistaken for a valid id.
  it("rejects a path-traversal payload", () => {
    expect(isValidUuid("../../auth/logout")).toBe(false);
  });

  it("rejects an embedded full URL", () => {
    expect(isValidUuid("http://evil.example/x")).toBe(false);
  });

  it("rejects a non-UUID string", () => {
    expect(isValidUuid("not-a-uuid")).toBe(false);
  });

  it("rejects an empty string", () => {
    expect(isValidUuid("")).toBe(false);
  });
});

describe("buildUploadHref", () => {
  it("builds the POST (new source) relay URL with no source param", () => {
    const href = buildUploadHref({ workspaceId: "ws-1", agentId: "agent-1" });
    expect(href).toBe("/api/knowledge/upload?ws=ws-1&agent=agent-1");
  });

  it("builds the PUT (new version) relay URL with a source param", () => {
    const href = buildUploadHref({ workspaceId: "ws-1", agentId: "agent-1", sourceId: "source-1" });
    expect(href).toBe("/api/knowledge/upload?ws=ws-1&agent=agent-1&source=source-1");
  });
});
