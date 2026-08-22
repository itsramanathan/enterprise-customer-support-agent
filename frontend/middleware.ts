import { NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE } from "@/lib/auth/session-cookie";

// Enforces the login wall for every dashboard route. This runs before any page renders,
// so there is no flash of authenticated content — the boundary is real, not cosmetic.
//
// This only checks cookie PRESENCE, not its HMAC signature — Edge Middleware can't use
// node:crypto. A forged or tampered cookie still passes this check, but it is caught right
// after: (dashboard)/layout.tsx calls readSession(), which verifies the signature and
// redirects to /login on failure. That is the actual auth boundary; this is the fast path.
//
// Deliberately does NOT redirect an already-cookied visitor away from /login here: doing
// that on presence alone creates an infinite loop for any invalid cookie (forged, or just
// stale after a SESSION_SECRET rotation) — middleware bounces it to /agents, the layout's
// verified readSession() rejects it and bounces back to /login, forever. The login page
// itself performs that redirect instead, using the real verified session (see login/page.tsx).
const PUBLIC_PATHS = ["/login", "/api/session"];

export function middleware(request: NextRequest) {
  const { pathname } = request.nextUrl;
  const isPublic = PUBLIC_PATHS.some((path) => pathname.startsWith(path));
  const hasSession = request.cookies.has(SESSION_COOKIE);

  if (!hasSession && !isPublic) {
    const loginUrl = new URL("/login", request.url);
    loginUrl.searchParams.set("from", pathname);
    return NextResponse.redirect(loginUrl);
  }

  return NextResponse.next();
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
