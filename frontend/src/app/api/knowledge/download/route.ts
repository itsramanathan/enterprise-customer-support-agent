import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE } from "@/lib/auth/session-cookie";
import { ApiErrorEnvelope } from "@/lib/types";

// The download-link trap (TASK-0013.3 brief): the session cookie is set on the FRONTEND origin
// (localhost:3000) by frontend/src/app/api/session/route.ts. The backend (`API_BASE_URL`) is a
// different origin — inside docker compose its hostname (e.g. http://app:8000) is not even
// resolvable from the browser, and even where it is, a plain <a href="{API_BASE_URL}/..."> would
// send no cookie and get a 401. So the download link must point HERE, at a same-origin route
// that reads the cookie, calls the backend server-side (where the cookie IS forwarded), and
// relays the response back to the browser.
//
// Mirrors frontend/src/app/api/session/route.ts's shape (apiClient-style proxy: non-ok upstream
// -> relay the backend's envelope and status verbatim, ApiUnreachableError-equivalent -> 502)
// plus api-client.ts's `sessionCookieHeader()` pattern for reading the cookie — both are
// reimplemented locally rather than imported because neither is exported from api-client.ts
// (TASK-0013.3 does not modify that file; it is TASK-0013.2's).
//
// `apiBaseUrl()` is intentionally read fresh from `process.env` at request time (never
// NEXT_PUBLIC_*, per api-client.ts:21-29 / INV-SEC-0001) — this is Node server code, never
// shipped to the browser bundle.
function apiBaseUrl(): string {
  return process.env.API_BASE_URL ?? "http://localhost:8000";
}

async function sessionCookieHeader(): Promise<Record<string, string>> {
  try {
    const store = await cookies();
    const raw = store.get(SESSION_COOKIE)?.value;
    return raw ? { Cookie: `${SESSION_COOKIE}=${raw}` } : {};
  } catch {
    return {};
  }
}

function isErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  return (
    typeof value === "object" &&
    value !== null &&
    "code" in value &&
    "message" in value &&
    "request_id" in value
  );
}

function missingParam(name: string): NextResponse {
  return jsonError(400, `Query parameter "${name}" is required.`);
}

// Review finding (rejected 0013.3 at fe0c3d5): ws/agent/source/version used to be interpolated
// raw into the upstream URL. A query value like `..%2F..%2Fauth%2Flogout` decodes to
// `../../auth/logout`, and spliced into a template-literal path that becomes a path segment
// this relay was never meant to reach — a traversal payload must never reach the network, not
// merely fail once it gets there. Every id the backend types as `uuid.UUID` is validated
// against this strict pattern BEFORE `fetch` is ever called; `encodeURIComponent` on top is
// defense in depth, not the primary control.
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function isValidUuid(value: string): boolean {
  return UUID_PATTERN.test(value);
}

function invalidParam(name: string): NextResponse {
  return jsonError(400, `Query parameter "${name}" must be a valid id.`);
}

function jsonError(status: number, message: string): NextResponse {
  const response = NextResponse.json(
    { code: "invalid_request", message, request_id: crypto.randomUUID() },
    { status },
  );
  response.headers.set("Cache-Control", "no-store");
  return response;
}

// §17.3 / §12.5 / §13.6: GET /api/knowledge/download?ws=&agent=&source=&version= — a
// cookie-forwarding relay for GET .../knowledge/sources/{sid}/versions/{vid}/download
// (editor+). Contract behaviors this route must preserve, all decided by the backend, never
// this route:
//   - 409 blob_not_available: a non-finalized OR flagged (§13.6) blob.
//   - 404 not_found: cross-tenant / non-membership.
//   - 403: a viewer (INV-AUTHZ-0001 — the client-side canMutate gate is cosmetic only).
// On success the response headers (Content-Type, Content-Length, Content-Disposition,
// X-Content-Type-Options) come from the UPSTREAM response, never synthesised here (§12.6: the
// stored file_name is what is echoed, this route never re-derives a filename). The body is
// streamed straight through (`upstream.body`) — never buffered into a variable via
// `arrayBuffer()`/`text()`, per INV-KNOW-0005 ("raw uploaded bytes ... never read back into the
// request/DB path" extends to this relay: it must never hold the bytes anywhere they could be
// logged or written).
export async function GET(req: NextRequest) {
  const params = req.nextUrl.searchParams;
  const ws = params.get("ws");
  const agent = params.get("agent");
  const source = params.get("source");
  const version = params.get("version");

  if (!ws) return missingParam("ws");
  if (!agent) return missingParam("agent");
  if (!source) return missingParam("source");
  if (!version) return missingParam("version");

  // Strict-UUID gate, checked before `fetch` is ever reachable — see UUID_PATTERN's doc
  // comment. Every one of these ids is a `uuid.UUID` path parameter on the backend route
  // (routes/knowledge.py), so nothing valid is ever excluded by this check.
  if (!isValidUuid(ws)) return invalidParam("ws");
  if (!isValidUuid(agent)) return invalidParam("agent");
  if (!isValidUuid(source)) return invalidParam("source");
  if (!isValidUuid(version)) return invalidParam("version");

  const cookieHeader = await sessionCookieHeader();
  const upstreamUrl =
    `${apiBaseUrl()}/api/v1/workspaces/${encodeURIComponent(ws)}/agents/${encodeURIComponent(agent)}` +
    `/knowledge/sources/${encodeURIComponent(source)}/versions/${encodeURIComponent(version)}/download`;

  let upstream: Response;
  try {
    upstream = await fetch(upstreamUrl, {
      headers: { ...cookieHeader },
      cache: "no-store",
    });
  } catch {
    return jsonError(502, "The file storage backend could not be reached.");
  }

  if (!upstream.ok) {
    const body = await upstream.json().catch(() => null);
    const envelope: ApiErrorEnvelope = isErrorEnvelope(body)
      ? body
      : {
          code: "unknown_error",
          message: `The download failed with status ${upstream.status}.`,
          request_id: upstream.headers.get("x-request-id") ?? "unknown",
        };
    const response = NextResponse.json(envelope, { status: upstream.status });
    response.headers.set("Cache-Control", "no-store");
    return response;
  }

  const headers = new Headers();
  for (const name of ["content-type", "content-length", "content-disposition", "x-content-type-options"]) {
    const value = upstream.headers.get(name);
    if (value) headers.set(name, value);
  }
  // Downloaded bytes are per-viewer/per-session-authorized (§12.5's editor+ gate) and can
  // change across versions/scan-status transitions — never cacheable by a shared cache.
  headers.set("Cache-Control", "no-store");

  return new NextResponse(upstream.body, { status: upstream.status, headers });
}
