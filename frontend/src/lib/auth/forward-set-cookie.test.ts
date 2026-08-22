import { describe, expect, it } from "vitest";
import { extractSetCookies } from "./forward-set-cookie";

describe("extractSetCookies", () => {
  it("reads multiple Set-Cookie values via headers.getSetCookie() when available", () => {
    const headers = {
      getSetCookie: () => ["ecsa_session=abc; HttpOnly; Path=/", "other=1; Path=/"],
      get: () => null,
    } as unknown as Headers;

    expect(extractSetCookies(headers)).toEqual([
      "ecsa_session=abc; HttpOnly; Path=/",
      "other=1; Path=/",
    ]);
  });

  it("falls back to a single get('set-cookie') value when getSetCookie is unavailable", () => {
    const headers = {
      get: (name: string) => (name === "set-cookie" ? "ecsa_session=abc; HttpOnly; Path=/" : null),
    } as unknown as Headers;

    expect(extractSetCookies(headers)).toEqual(["ecsa_session=abc; HttpOnly; Path=/"]);
  });

  it("returns an empty array when no cookie was set", () => {
    const headers = {
      getSetCookie: () => [],
      get: () => null,
    } as unknown as Headers;

    expect(extractSetCookies(headers)).toEqual([]);
  });
});
