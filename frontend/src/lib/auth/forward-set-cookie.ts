// Node's fetch (undici, what Next.js's server-side `fetch` runs on) exposes
// `Headers.getSetCookie()` for multi-value Set-Cookie headers; older/non-undici Headers
// implementations only expose a single combined value via `get("set-cookie")`. Callers must
// forward the raw string(s) verbatim — never re-derive flags (HttpOnly/Secure/SameSite/
// Path/Max-Age) on the frontend, since only the backend knows what it actually set.
export function extractSetCookies(headers: Headers): string[] {
  const withGetSetCookie = headers as Headers & { getSetCookie?: () => string[] };
  if (typeof withGetSetCookie.getSetCookie === "function") {
    return withGetSetCookie.getSetCookie();
  }
  const single = headers.get("set-cookie");
  return single ? [single] : [];
}
