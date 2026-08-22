import { NextRequest, NextResponse } from "next/server";
import { apiClient } from "@/lib/api-client";
import { extractSetCookies } from "@/lib/auth/forward-set-cookie";
import { SESSION_COOKIE } from "@/lib/auth/session-cookie";
import { ApiErrorEnvelope, ApiUnreachableError } from "@/lib/types";

// The backend now owns identity (docs/specs/phase1-contracts.md §0/§1/§6): this route is a
// thin proxy from the browser's same-origin fetch to POST /api/v1/auth/login and
// POST /api/v1/auth/logout. It never mints or verifies a session cookie itself — it relays
// whatever Set-Cookie the backend issued, verbatim, so the frontend never has to guess or
// re-derive cookie flags (httpOnly/secure/sameSite/maxAge) that only the backend knows.
export async function POST(req: NextRequest) {
  const body = await req.json().catch(() => null);
  const email = typeof body?.email === "string" ? body.email.trim() : "";
  const secret = typeof body?.secret === "string" && body.secret.length > 0 ? body.secret : undefined;

  if (!email) {
    return NextResponse.json(
      { code: "invalid_request", message: "Email is required to sign in.", request_id: crypto.randomUUID() },
      { status: 400 },
    );
  }

  let backendResponse: Response;
  try {
    backendResponse = await apiClient.loginRaw(email, secret);
  } catch (cause) {
    const message =
      cause instanceof ApiUnreachableError ? cause.message : "The identity backend could not be reached.";
    return NextResponse.json(
      { code: "upstream_unreachable", message, request_id: crypto.randomUUID() },
      { status: 502 },
    );
  }

  const responseBody = await backendResponse.json().catch(() => null);

  if (!backendResponse.ok) {
    const envelope: ApiErrorEnvelope = isErrorEnvelope(responseBody)
      ? responseBody
      : {
          code: "unknown_error",
          message: `The identity backend returned status ${backendResponse.status}.`,
          request_id: crypto.randomUUID(),
        };
    return NextResponse.json(envelope, { status: backendResponse.status });
  }

  const response = NextResponse.json(responseBody);
  for (const cookie of extractSetCookies(backendResponse.headers)) {
    response.headers.append("Set-Cookie", cookie);
  }
  return response;
}

export async function DELETE() {
  const response = NextResponse.json({ ok: true });
  try {
    const backendResponse = await apiClient.logoutRaw();
    const forwarded = extractSetCookies(backendResponse.headers);
    if (forwarded.length > 0) {
      for (const cookie of forwarded) {
        response.headers.append("Set-Cookie", cookie);
      }
      return response;
    }
  } catch {
    // Fall through: sign-out must never strand the user signed in locally just because the
    // backend was unreachable — clear the cookie ourselves below.
  }

  response.cookies.set(SESSION_COOKIE, "", { path: "/", maxAge: 0 });
  return response;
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
