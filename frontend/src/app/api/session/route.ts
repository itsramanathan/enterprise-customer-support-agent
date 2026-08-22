import { NextRequest, NextResponse } from "next/server";
import { encodeSession, SESSION_COOKIE } from "@/lib/auth/session";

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

  const response = NextResponse.json({ ok: true });
  response.cookies.set(SESSION_COOKIE, encodeSession({ workspaceName, email }), {
    httpOnly: true,
    sameSite: "lax",
    path: "/",
    maxAge: 60 * 60 * 24 * 7,
  });
  return response;
}

export async function DELETE() {
  const response = NextResponse.json({ ok: true });
  response.cookies.delete(SESSION_COOKIE);
  return response;
}
