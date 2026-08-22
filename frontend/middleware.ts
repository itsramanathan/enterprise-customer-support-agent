import { NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE } from "@/lib/auth/session-cookie";

// Enforces the login wall for every dashboard route. This runs before any page renders,
// so there is no flash of authenticated content — the boundary is real, not cosmetic.
//
// This only checks cookie PRESENCE, never its signature. A forged or tampered cookie passes
// this check, and that is fine: the cookie is verified by the BACKEND on every API call
// (docs/specs/phase1-contracts.md §1), so a forged one buys nothing — (dashboard)/layout.tsx
// calls apiClient.getMe(), which fails against FastAPI and redirects to /login. That
// server-side verification is the actual auth boundary; this is the fast path that avoids a
// flash of authenticated content.
//
// Deliberately does NOT redirect an already-cookied visitor away from /login here: doing
// that on presence alone creates an infinite loop for any invalid cookie (forged, or just
// stale after a signing-secret rotation) — middleware bounces it to /agents, the layout's
// verified getMe() rejects it and bounces back to /login, forever. The login page itself
// performs that redirect instead, using the real verified session (see login/page.tsx).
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
