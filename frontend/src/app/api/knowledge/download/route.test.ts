import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GET } from "./route";

// Review finding (rejected 0013.3 at fe0c3d5): ws/agent/source/version were interpolated raw
// into the upstream URL — a query value like `..%2F..%2Fauth%2Flogout` decodes to
// `../../auth/logout` and, spliced into a template-literal path, walks the upstream URL
// somewhere the download route was never meant to reach. Every id must be validated as a
// strict UUID BEFORE fetch is ever called — a traversal payload must never reach the network,
// not merely fail there.
const VALID_UUID = "11111111-1111-4111-8111-111111111111";
const OTHER_VALID_UUID = "22222222-2222-4222-8222-222222222222";

function makeRequest(params: Record<string, string>): NextRequest {
  const url = new URL("http://localhost:3000/api/knowledge/download");
  for (const [key, value] of Object.entries(params)) {
    url.searchParams.set(key, value);
  }
  return new NextRequest(url);
}

function validParams(overrides: Partial<Record<"ws" | "agent" | "source" | "version", string>> = {}) {
  return {
    ws: VALID_UUID,
    agent: OTHER_VALID_UUID,
    source: VALID_UUID,
    version: OTHER_VALID_UUID,
    ...overrides,
  };
}

describe("GET /api/knowledge/download", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("rejects a path-traversal source id with 400 and never calls fetch", async () => {
    const req = makeRequest(validParams({ source: "../../auth/logout" }));
    const response = await GET(req);
    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects a path-traversal ws id with 400 and never calls fetch", async () => {
    const req = makeRequest(validParams({ ws: "../../../etc/passwd" }));
    const response = await GET(req);
    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects an agent id embedding a full URL with 400 and never calls fetch", async () => {
    const req = makeRequest(validParams({ agent: "http://evil.example/x" }));
    const response = await GET(req);
    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects a non-UUID version id with 400 and never calls fetch", async () => {
    const req = makeRequest(validParams({ version: "not-a-uuid" }));
    const response = await GET(req);
    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("accepts strict UUIDs, calls fetch with an upstream URL, and sets Cache-Control: no-store", async () => {
    fetchMock.mockResolvedValue(
      new Response(new Blob(["hello"]), {
        status: 200,
        headers: { "content-type": "text/plain", "content-length": "5" },
      }),
    );
    const req = makeRequest(validParams());
    const response = await GET(req);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [calledUrl] = fetchMock.mock.calls[0] as [string];
    expect(calledUrl).toContain(`/knowledge/sources/${VALID_UUID}/versions/${OTHER_VALID_UUID}/download`);
    expect(response.headers.get("cache-control")).toBe("no-store");
  });

  // Review minor (accepted 63489d5, "relay error codes"): jsonError used to hardcode
  // code: "invalid_request" for every locally-originated error, including this 502 — a
  // caller filtering on `code` can't tell "you sent a bad id" from "the backend is down".
  it("reports code upstream_unreachable (not invalid_request) when the backend cannot be reached", async () => {
    fetchMock.mockRejectedValue(new Error("connection refused"));
    const req = makeRequest(validParams());
    const response = await GET(req);
    expect(response.status).toBe(502);
    const body = await response.json();
    expect(body.code).toBe("upstream_unreachable");
  });
});
