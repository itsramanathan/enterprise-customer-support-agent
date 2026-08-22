// Just the cookie name — deliberately dependency-free (no node:crypto, no next/headers) so
// middleware.ts can import it without pulling Node-only modules into the Edge Runtime bundle.
// The cookie itself is now issued and verified by the BACKEND
// (docs/specs/phase1-contracts.md §1): the frontend never mints or validates it, it only
// forwards it. Middleware checks presence for the redirect; the dashboard layout's
// apiClient.getMe() call is the real gate, and the signature check happens in FastAPI.
export const SESSION_COOKIE = "ecsa_session";
