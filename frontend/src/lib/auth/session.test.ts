import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { encodeSession, verifySignedSession } from "./session";

const VALID_SECRET = "a".repeat(32);

describe("session signing", () => {
  const originalSecret = process.env.SESSION_SECRET;

  beforeEach(() => {
    process.env.SESSION_SECRET = VALID_SECRET;
  });

  afterEach(() => {
    process.env.SESSION_SECRET = originalSecret;
  });

  it("round-trips a correctly signed cookie", () => {
    const cookie = encodeSession({ workspaceName: "Acme", email: "a@acme.com" });
    expect(cookie).not.toBeNull();
    expect(verifySignedSession(cookie as string)).toEqual({
      workspaceName: "Acme",
      email: "a@acme.com",
    });
  });

  it("rejects a forged, unsigned cookie", () => {
    const forgedPayload = Buffer.from(
      JSON.stringify({ workspaceName: "x", email: "attacker@x" }),
      "utf-8",
    ).toString("base64url");
    // No signature at all, and a signature-shaped suffix that was never HMAC'd.
    expect(verifySignedSession(forgedPayload)).toBeNull();
    expect(verifySignedSession(`${forgedPayload}.not-a-real-signature`)).toBeNull();
  });

  it("rejects a tampered payload even with a valid-looking signature", () => {
    const cookie = encodeSession({ workspaceName: "Acme", email: "a@acme.com" }) as string;
    const signature = cookie.split(".")[1];
    const tamperedPayload = Buffer.from(
      JSON.stringify({ workspaceName: "Acme", email: "attacker@evil.com" }),
      "utf-8",
    ).toString("base64url");
    expect(verifySignedSession(`${tamperedPayload}.${signature}`)).toBeNull();
  });

  it("does not throw on a signature whose length differs from the expected HMAC", () => {
    const cookie = encodeSession({ workspaceName: "Acme", email: "a@acme.com" }) as string;
    const [payload] = cookie.split(".");
    expect(() => verifySignedSession(`${payload}.short`)).not.toThrow();
    expect(verifySignedSession(`${payload}.short`)).toBeNull();
  });

  it("fails closed when SESSION_SECRET is unset", () => {
    delete process.env.SESSION_SECRET;
    expect(encodeSession({ workspaceName: "Acme", email: "a@acme.com" })).toBeNull();

    process.env.SESSION_SECRET = VALID_SECRET;
    const cookie = encodeSession({ workspaceName: "Acme", email: "a@acme.com" }) as string;
    delete process.env.SESSION_SECRET;
    expect(verifySignedSession(cookie)).toBeNull();
  });

  it("fails closed when SESSION_SECRET is shorter than 32 bytes", () => {
    process.env.SESSION_SECRET = "too-short";
    expect(encodeSession({ workspaceName: "Acme", email: "a@acme.com" })).toBeNull();
  });
});
