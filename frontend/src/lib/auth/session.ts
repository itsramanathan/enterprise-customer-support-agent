import { createHmac, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";
import { SESSION_COOKIE } from "./session-cookie";

// Phase 0 ships a local-only identity provider: it establishes a real, server-verified
// session boundary without depending on the Phase 1 workspace/membership backend.
// It is deliberately not "no auth" — every dashboard route is gated behind it (see middleware.ts).
//
// The cookie value is signed (HMAC-SHA256), not just base64-encoded: an unsigned cookie can
// be forged from the browser console, since httpOnly only blocks script *reads*, not writes
// of an arbitrary value. Signing makes a forged or tampered cookie fail verification.
export { SESSION_COOKIE };

const MIN_SECRET_LENGTH = 32;

export interface LocalSession {
  workspaceName: string;
  email: string;
}

/**
 * Returns the signing secret, or null if it is unset or too short. Callers MUST treat null
 * as "refuse to issue or accept sessions" — never fall back to an unsigned or default secret.
 */
function getSessionSecret(): string | null {
  const secret = process.env.SESSION_SECRET;
  if (!secret || secret.length < MIN_SECRET_LENGTH) return null;
  return secret;
}

function sign(payload: string, secret: string): string {
  return createHmac("sha256", secret).update(payload).digest("base64url");
}

function isLocalSession(value: unknown): value is LocalSession {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as LocalSession).workspaceName === "string" &&
    typeof (value as LocalSession).email === "string"
  );
}

/** Builds the signed `<payload>.<hmac>` cookie value, or null if no valid secret is configured. */
export function encodeSession(session: LocalSession): string | null {
  const secret = getSessionSecret();
  if (!secret) return null;
  const payload = Buffer.from(JSON.stringify(session), "utf-8").toString("base64url");
  return `${payload}.${sign(payload, secret)}`;
}

/**
 * Verifies a raw cookie value against the current SESSION_SECRET. Pure function (no cookie
 * store access) so it can be unit tested directly against forged/tampered/missing-secret cases.
 */
export function verifySignedSession(raw: string): LocalSession | null {
  const secret = getSessionSecret();
  if (!secret) return null;

  const separatorIndex = raw.lastIndexOf(".");
  if (separatorIndex === -1) return null;
  const payload = raw.slice(0, separatorIndex);
  const signature = raw.slice(separatorIndex + 1);

  const expected = Buffer.from(sign(payload, secret));
  const actual = Buffer.from(signature);
  // timingSafeEqual throws on a buffer-length mismatch — treat that as a failed
  // verification, not a 500, since an attacker fully controls the cookie's length.
  if (expected.length !== actual.length) return null;
  if (!timingSafeEqual(expected, actual)) return null;

  let parsed: unknown;
  try {
    parsed = JSON.parse(Buffer.from(payload, "base64url").toString("utf-8"));
  } catch {
    return null;
  }
  return isLocalSession(parsed) ? parsed : null;
}

export async function readSession(): Promise<LocalSession | null> {
  const store = await cookies();
  const raw = store.get(SESSION_COOKIE)?.value;
  if (!raw) return null;
  return verifySignedSession(raw);
}
