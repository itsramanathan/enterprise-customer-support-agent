import { cookies } from "next/headers";

// Phase 0 ships a local-only identity provider: it establishes a real, server-verified
// session boundary without depending on the Phase 1 workspace/membership backend.
// It is deliberately not "no auth" — every dashboard route is gated behind it (see middleware.ts).
export const SESSION_COOKIE = "ecsa_session";

export interface LocalSession {
  workspaceName: string;
  email: string;
}

export async function readSession(): Promise<LocalSession | null> {
  const store = await cookies();
  const raw = store.get(SESSION_COOKIE)?.value;
  if (!raw) return null;
  try {
    return JSON.parse(Buffer.from(raw, "base64url").toString("utf-8")) as LocalSession;
  } catch {
    return null;
  }
}

export function encodeSession(session: LocalSession): string {
  return Buffer.from(JSON.stringify(session), "utf-8").toString("base64url");
}
