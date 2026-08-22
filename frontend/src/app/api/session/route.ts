import { NextRequest, NextResponse } from "next/server";
import { encodeSession, SESSION_COOKIE } from "@/lib/auth/session";

const COOKIE_PATH = "/";

// `secure` must hold on anything but local development — Next sets NODE_ENV=development only
// for `next dev`, so this defaults to secure and only relaxes for that explicit local case.
const SECURE_COOKIE = process.env.NODE_ENV !== "development";

// The local identity provider's sign-in and sign-out endpoint. See src/lib/auth/session.ts.
export async function POST(req: NextRequest) {
  const body = await req.json().catch(() => null);
  const workspaceName = typeof body?.workspaceName === "string" ? body.workspaceName.trim() : "";
  const email = typeof body?.email === "string" ? body.email.trim() : "";

  if (!workspaceName || !email) {
    return NextResponse.json(
      {
        code: "invalid_request",
        message: "Workspace name and email are required to sign in.",
        request_id: crypto.randomUUID(),
      },
      { status: 400 },
    );
  }

  const cookieValue = encodeSession({ workspaceName, email });
  if (!cookieValue) {
    // Fail closed: an unset or too-short SESSION_SECRET must never degrade to issuing an
    // unsigned (forgeable) session.
    return NextResponse.json(
      {
        code: "session_secret_not_configured",
        message: "The server cannot issue a session because SESSION_SECRET is not configured.",
        request_id: crypto.randomUUID(),
      },
      { status: 500 },
    );
  }

  const response = NextResponse.json({ ok: true });
  response.cookies.set(SESSION_COOKIE, cookieValue, {
    httpOnly: true,
    secure: SECURE_COOKIE,
    sameSite: "lax",
    path: COOKIE_PATH,
    maxAge: 60 * 60 * 24 * 7,
  });
  return response;
}

export async function DELETE() {
  const response = NextResponse.json({ ok: true });
  // Must match the path the cookie was set with, or the browser treats this as a different
  // cookie and the delete silently misses.
  response.cookies.set(SESSION_COOKIE, "", {
    httpOnly: true,
    secure: SECURE_COOKIE,
    sameSite: "lax",
    path: COOKIE_PATH,
    maxAge: 0,
  });
  return response;
}
