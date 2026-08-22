const DEFAULT_DESTINATION = "/agents";

/**
 * Reduces an untrusted `?from=` query value to a same-origin relative path, or the default
 * destination. Guards against an open redirect: the value must be a single-slash relative
 * path — `//evil.com` (protocol-relative) and a backslash variant (`/\evil.com`, which some
 * browsers still treat as protocol-relative) are both rejected.
 */
export function resolveSafeRedirect(rawFrom: string | null): string {
  if (!rawFrom) return DEFAULT_DESTINATION;
  if (!rawFrom.startsWith("/")) return DEFAULT_DESTINATION;
  if (rawFrom.startsWith("//")) return DEFAULT_DESTINATION;
  if (rawFrom.includes("\\")) return DEFAULT_DESTINATION;
  return rawFrom;
}
