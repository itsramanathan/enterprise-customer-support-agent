import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { POST, PUT } from "./route";

// Review finding (rejected 0013.3 at fe0c3d5): the upload path was going through a Next server
// action, which means the browser's multipart body would have been read into memory as a
// FormData/Blob inside the Next server process before ever reaching the backend — the opposite
// of contracts §12.3's "refused before any body byte is read" and INV-KNOW-0005 ("raw uploaded
// bytes have exactly one home"). This route handler exists so the request body is forwarded as
// a live stream: `request.body` passed straight to `fetch`'s `body` option, never
// `.formData()`/`.arrayBuffer()`'d first.
const VALID_UUID = "11111111-1111-4111-8111-111111111111";
const OTHER_VALID_UUID = "22222222-2222-4222-8222-222222222222";
const SOURCE_UUID = "33333333-3333-4333-8333-333333333333";

function makeUploadRequest(opts: {
  method: "POST" | "PUT";
  params: Record<string, string>;
  contentType?: string | null;
  contentLength?: string | null;
  withBody?: boolean;
}): NextRequest {
  const url = new URL("http://localhost:3000/api/knowledge/upload");
  for (const [key, value] of Object.entries(opts.params)) {
    url.searchParams.set(key, value);
  }
  const headers = new Headers();
  if (opts.contentType !== null) {
    headers.set("content-type", opts.contentType ?? "multipart/form-data; boundary=----test");
  }
  if (opts.contentLength !== null) {
    headers.set("content-length", opts.contentLength ?? "9");
  }
  const body =
    opts.withBody === false
      ? undefined
      : new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(new TextEncoder().encode("file-body"));
            controller.close();
          },
        });
  return new NextRequest(
    url,
    {
      method: opts.method,
      headers,
      body,
      // Node's fetch (undici) requires `duplex: "half"` on any request constructed with a
      // stream body, including the incoming test request itself. Not in every published
      // RequestInit type, hence the cast on the whole init object below.
      duplex: body ? "half" : undefined,
    } as unknown as ConstructorParameters<typeof NextRequest>[1],
  );
}

describe("POST /api/knowledge/upload", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("passes the request body through to fetch unbuffered, with duplex half", async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ source: { id: SOURCE_UUID } }), {
        status: 201,
        headers: { "content-type": "application/json" },
      }),
    );
    const req = makeUploadRequest({ method: "POST", params: { ws: VALID_UUID, agent: OTHER_VALID_UUID } });
    const bodyRef = req.body;

    await POST(req);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [calledUrl, init] = fetchMock.mock.calls[0] as [string, RequestInit & { duplex?: string }];
    expect(calledUrl).toContain(`/workspaces/${VALID_UUID}/agents/${OTHER_VALID_UUID}/knowledge/sources/upload`);
    // Reference equality: proves the handler forwarded the ORIGINAL stream rather than reading
    // it (a `.formData()`/`.arrayBuffer()` read replaces/consumes the stream, so the object
    // fetch receives would no longer be `bodyRef`).
    expect(init.body).toBe(bodyRef);
    expect(init.duplex).toBe("half");
  });

  it("forwards Content-Type (with boundary) and Content-Length to the upstream request", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ source: {} }), { status: 201 }));
    const req = makeUploadRequest({
      method: "POST",
      params: { ws: VALID_UUID, agent: OTHER_VALID_UUID },
      contentType: "multipart/form-data; boundary=----abc123",
      contentLength: "42",
    });

    await POST(req);

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const headers = new Headers(init.headers);
    expect(headers.get("content-type")).toBe("multipart/form-data; boundary=----abc123");
    expect(headers.get("content-length")).toBe("42");
  });

  it("relays a 411 length_required response from the backend verbatim", async () => {
    const envelope = { code: "length_required", message: "Content-Length is required.", request_id: "req-1" };
    fetchMock.mockResolvedValue(new Response(JSON.stringify(envelope), { status: 411 }));
    const req = makeUploadRequest({ method: "POST", params: { ws: VALID_UUID, agent: OTHER_VALID_UUID } });

    const response = await POST(req);

    expect(response.status).toBe(411);
    const body = await response.json();
    expect(body).toEqual(envelope);
  });

  it("rejects a path-traversal workspace id with 400 and never calls fetch", async () => {
    const req = makeUploadRequest({ method: "POST", params: { ws: "../../auth/logout", agent: OTHER_VALID_UUID } });
    const response = await POST(req);
    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  // Review minors (accepted 63489d5, "relay error codes"):
  it("reports code upstream_unreachable (not invalid_request) when the backend cannot be reached", async () => {
    fetchMock.mockRejectedValue(new Error("connection refused"));
    const req = makeUploadRequest({ method: "POST", params: { ws: VALID_UUID, agent: OTHER_VALID_UUID } });
    const response = await POST(req);
    expect(response.status).toBe(502);
    const body = await response.json();
    expect(body.code).toBe("upstream_unreachable");
  });

  it("relays a 2xx upstream response verbatim even when its body is not JSON", async () => {
    fetchMock.mockResolvedValue(
      new Response("not json", { status: 201, headers: { "content-type": "text/plain" } }),
    );
    const req = makeUploadRequest({ method: "POST", params: { ws: VALID_UUID, agent: OTHER_VALID_UUID } });
    const response = await POST(req);
    expect(response.status).toBe(201);
    const text = await response.text();
    expect(text).toBe("not json");
  });
});

describe("PUT /api/knowledge/upload", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("PUTs to the version-upload path for the given source", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ source: {} }), { status: 200 }));
    const req = makeUploadRequest({
      method: "PUT",
      params: { ws: VALID_UUID, agent: OTHER_VALID_UUID, source: SOURCE_UUID },
    });

    await PUT(req);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [calledUrl, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(calledUrl).toContain(
      `/workspaces/${VALID_UUID}/agents/${OTHER_VALID_UUID}/knowledge/sources/${SOURCE_UUID}/upload`,
    );
    expect(init.method).toBe("PUT");
  });

  it("requires a source id and rejects a path-traversal one with 400, never calling fetch", async () => {
    const req = makeUploadRequest({
      method: "PUT",
      params: { ws: VALID_UUID, agent: OTHER_VALID_UUID, source: "../../auth/logout" },
    });
    const response = await PUT(req);
    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects a PUT with no source query param with 400, never calling fetch", async () => {
    const req = makeUploadRequest({ method: "PUT", params: { ws: VALID_UUID, agent: OTHER_VALID_UUID } });
    const response = await PUT(req);
    expect(response.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
