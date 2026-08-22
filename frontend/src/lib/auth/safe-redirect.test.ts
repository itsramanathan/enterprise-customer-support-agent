import { describe, expect, it } from "vitest";
import { resolveSafeRedirect } from "./safe-redirect";

describe("resolveSafeRedirect", () => {
  it("falls back to /agents when there is no from param", () => {
    expect(resolveSafeRedirect(null)).toBe("/agents");
  });

  it("falls back to /agents for an absolute off-site URL", () => {
    expect(resolveSafeRedirect("https://evil.com")).toBe("/agents");
  });

  it("falls back to /agents for a protocol-relative URL", () => {
    expect(resolveSafeRedirect("//evil.com")).toBe("/agents");
  });

  it("falls back to /agents for a backslash variant", () => {
    expect(resolveSafeRedirect("/\\evil.com")).toBe("/agents");
    expect(resolveSafeRedirect("\\evil.com")).toBe("/agents");
  });

  it("preserves a legitimate relative path", () => {
    expect(resolveSafeRedirect("/agents/demo-agent/playground/overview")).toBe(
      "/agents/demo-agent/playground/overview",
    );
  });
});
