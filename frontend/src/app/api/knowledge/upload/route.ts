import { NextRequest, NextResponse } from "next/server";
import { isValidUuid } from "@/lib/knowledge-upload";
import { apiBaseUrl, jsonError, relayUpstreamError, sessionCookieHeader } from "../_relay";

// Review finding (rejected 0013.3 at fe0c3d5): uploads were going through a Next server action
// (`uploadSourceAction`/`uploadSourceVersionAction`), which means the browser's multipart body
// gets read into memory as a `FormData` inside the Next server process before ever reaching the
// backend — the opposite of contracts §12.3 ("refused before any body byte is read") and
// INV-KNOW-0005 ("raw uploaded bytes have exactly one home ... never read back into the
// request/DB path", which this relay reads as extending to the frontend server too). This route
// exists so the upload body is forwarded as a live, unbuffered stream instead: `request.body`
// (a ReadableStream) is passed straight through to the outbound `fetch`'s `body` option — this
// handler never calls `.formData()`/`.arrayBuffer()`/`.text()` on the incoming request, which
// would consume the stream and hold the whole file in the Node process's memory.
//
// `duplex: "half"` is required by Node's fetch (undici) whenever the request body is a stream
// (TC39/WHATWG's newer RequestInit field; not yet in every published `lib.dom.d.ts`, hence the
// cast below).
//
// UUID validation mirrors the download relay's (same `isValidUuid`, same "before fetch is ever
// reachable" rule) — a traversal or embedded-URL payload in ws/agent/source must never reach the
// network.
//
// §12.3's own pre-read refusal (missing/mismatched Content-Length -> 411/413) is NOT
// reimplemented here — this relay forwards whatever Content-Type/Content-Length the browser's
// own `fetch(FormData)` call computed, unmodified, and lets the backend be the single place that
// enforces the limit. Relaying its 411/413 response verbatim (never re-authored, §2.1) is this
// route's whole job on that front.
function forwardableHeaders(req: NextRequest): Headers {
  const headers = new Headers();
  const contentType = req.headers.get("content-type");
  const contentLength = req.headers.get("content-length");
  if (contentType) headers.set("content-type", contentType);
  if (contentLength) headers.set("content-length", contentLength);
  return headers;
}

function missingParam(name: string): NextResponse {
  return jsonError(400, `Query parameter "${name}" is required.`);
}

function invalidParam(name: string): NextResponse {
  return jsonError(400, `Query parameter "${name}" must be a valid id.`);
}

async function relay(req: NextRequest, method: "POST" | "PUT", upstreamPath: string): Promise<NextResponse> {
  const cookieHeader = await sessionCookieHeader();
  const headers = forwardableHeaders(req);
  for (const [key, value] of Object.entries(cookieHeader)) {
    headers.set(key, value);
  }

  let upstream: Response;
  try {
    upstream = await fetch(`${apiBaseUrl()}${upstreamPath}`, {
      method,
      headers,
      body: req.body,
      cache: "no-store",
      // Not yet in every published RequestInit type; required at runtime by undici whenever
      // `body` is a ReadableStream.
      duplex: "half",
    } as RequestInit);
  } catch {
    return jsonError(502, "The file storage backend could not be reached.", "upstream_unreachable");
  }

  if (!upstream.ok) {
    return relayUpstreamError(upstream);
  }

  // Unlike the download relay, a successful upload response is a small JSON envelope
  // (`{source: KnowledgeSource}`), never raw file bytes — buffering it here does not touch
  // INV-KNOW-0005 (that invariant is about the uploaded BYTES, which never pass through this
  // buffering step; only the backend's own small JSON acknowledgement does).
  //
  // Review minor (accepted 63489d5, "relay error codes"): this used to `.json().catch(() =>
  // null)` and always call `NextResponse.json(body, ...)` — a 2xx upstream response whose body
  // is not valid JSON (which should never happen per the contract, but a relay must not turn
  // "unexpected" into "silently discarded") became `NextResponse.json(null)`, throwing the real
  // response body away. Read the text once; only re-encode as JSON if it actually parses,
  // otherwise relay the raw text with the upstream's own Content-Type — verbatim either way,
  // never re-authored (§2.1).
  const text = await upstream.text();
  let response: NextResponse;
  try {
    response = NextResponse.json(JSON.parse(text), { status: upstream.status });
  } catch {
    response = new NextResponse(text, {
      status: upstream.status,
      headers: { "content-type": upstream.headers.get("content-type") ?? "text/plain" },
    });
  }
  response.headers.set("Cache-Control", "no-store");
  return response;
}

// POST /api/knowledge/upload?ws=&agent= -> POST .../knowledge/sources/upload (§12.3, editor+):
// creates a new file source (201, version 1).
export async function POST(req: NextRequest) {
  const params = req.nextUrl.searchParams;
  const ws = params.get("ws");
  const agent = params.get("agent");

  if (!ws) return missingParam("ws");
  if (!agent) return missingParam("agent");
  if (!isValidUuid(ws)) return invalidParam("ws");
  if (!isValidUuid(agent)) return invalidParam("agent");

  const upstreamPath =
    `/api/v1/workspaces/${encodeURIComponent(ws)}/agents/${encodeURIComponent(agent)}` +
    `/knowledge/sources/upload`;
  return relay(req, "POST", upstreamPath);
}

// PUT /api/knowledge/upload?ws=&agent=&source= -> PUT .../knowledge/sources/{sid}/upload
// (§12.3, editor+, §1 "edit = new version"): appends version N+1 to an existing file source.
export async function PUT(req: NextRequest) {
  const params = req.nextUrl.searchParams;
  const ws = params.get("ws");
  const agent = params.get("agent");
  const source = params.get("source");

  if (!ws) return missingParam("ws");
  if (!agent) return missingParam("agent");
  if (!source) return missingParam("source");
  if (!isValidUuid(ws)) return invalidParam("ws");
  if (!isValidUuid(agent)) return invalidParam("agent");
  if (!isValidUuid(source)) return invalidParam("source");

  const upstreamPath =
    `/api/v1/workspaces/${encodeURIComponent(ws)}/agents/${encodeURIComponent(agent)}` +
    `/knowledge/sources/${encodeURIComponent(source)}/upload`;
  return relay(req, "PUT", upstreamPath);
}
