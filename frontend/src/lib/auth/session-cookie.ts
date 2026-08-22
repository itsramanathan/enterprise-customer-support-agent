// Just the cookie name — deliberately dependency-free (no node:crypto, no next/headers) so
// middleware.ts can import it without pulling Node-only modules into the Edge Runtime bundle.
// Signature verification itself only ever runs in Node.js (see session.ts), which is fine:
// middleware only needs to know a cookie is present to redirect; the dashboard layout's
// readSession() call is the actual signature-verifying gate (see (dashboard)/layout.tsx).
export const SESSION_COOKIE = "ecsa_session";
