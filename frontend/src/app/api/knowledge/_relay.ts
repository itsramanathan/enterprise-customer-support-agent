import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { SESSION_COOKIE } from "@/lib/auth/session-cookie";
import { ApiErrorEnvelope } from "@/lib/types";

// Shared by both same-origin relay routes under app/api/knowledge/** (download, upload).
// Neither `apiBaseUrl`/`sessionCookieHeader` nor the envelope-relay helpers are exported from
// api-client.ts (TASK-0013.3 does not modify that file — it is TASK-0013.2's, EXP-0004), so
// they are reimplemented here once and shared by every relay route this task owns, rather than
// duplicated per route.
//
// `apiBaseUrl()` is intentionally read fresh from `process.env` at request time (never
// NEXT_PUBLIC_*, per api-client.ts:21-29 / INV-SEC-0001) — this is Node server code, never
// shipped to the browser bundle.
export function apiBaseUrl(): string {
  return process.env.API_BASE_URL ?? "http://localhost:8000";
}

// `cookies()` only resolves inside a Next.js request scope; outside one it throws, and that
// must degrade to "send no cookie" rather than crash the caller (mirrors api-client.ts's
// `sessionCookieHeader()`).
export async function sessionCookieHeader(): Promise<Record<string, string>> {
  try {
    const store = await cookies();
    const raw = store.get(SESSION_COOKIE)?.value;
    return raw ? { Cookie: `${SESSION_COOKIE}=${raw}` } : {};
  } catch {
    return {};
  }
}

export function isErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  return (
    typeof value === "object" &&
    value !== null &&
    "code" in value &&
    "message" in value &&
    "request_id" in value
  );
}

// Every locally-originated error response (missing/invalid query param, unreachable upstream)
// goes through this so `Cache-Control: no-store` is never forgotten on one path — a relay
// response is per-session-authorized and must never be cacheable by a shared cache.
//
// Review minor (accepted 63489d5, "relay error codes"): `code` used to be hardcoded to
// "invalid_request" for every caller, including the unreachable-upstream 502 — a caller
// filtering on `code` could not tell "you sent a bad id" from "the backend is down". Callers
// now pass their own code; `invalid_request` stays the default for the (still most common)
// bad-query-param case.
export function jsonError(status: number, message: string, code: string = "invalid_request"): NextResponse {
  const response = NextResponse.json({ code, message, request_id: crypto.randomUUID() }, { status });
  response.headers.set("Cache-Control", "no-store");
  return response;
}

// Relays a non-ok upstream response's envelope and status verbatim (never re-authored — §2.1's
// translated-message-with-support-code policy), also stamped `no-store`.
export async function relayUpstreamError(upstream: Response): Promise<NextResponse> {
  const body = await upstream.json().catch(() => null);
  const envelope: ApiErrorEnvelope = isErrorEnvelope(body)
    ? body
    : {
        code: "unknown_error",
        message: `The request failed with status ${upstream.status}.`,
        request_id: upstream.headers.get("x-request-id") ?? "unknown",
      };
  const response = NextResponse.json(envelope, { status: upstream.status });
  response.headers.set("Cache-Control", "no-store");
  return response;
}
