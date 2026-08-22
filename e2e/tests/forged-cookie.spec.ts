import { test, expect } from "@playwright/test";

const SESSION_COOKIE = "ecsa_session";

// Guards the two real defects together: (1) a forged/unsigned cookie must not authenticate,
// and (2) rejecting it must not become the /login <-> /agents infinite redirect loop that
// occurred when middleware's presence-only check and the layout's verification disagreed.
// Rejection is no longer a local HMAC check in the Next layout — the frontend never verifies
// the cookie's signature at all now. middleware.ts only checks cookie PRESENCE (fast path, no
// flash of authenticated content); (dashboard)/layout.tsx calls apiClient.getMe(), and it is
// the BACKEND that rejects a forged/tampered cookie on that call (docs/specs/phase1-contracts.md
// §0/§1), which is what sends the layout back to /login. Redirects are followed manually with
// a hard bound so a reintroduced loop fails fast instead of hanging the suite.
test("a forged session cookie is rejected in a single redirect hop, not a loop", async ({ page, context, baseURL }) => {
  await context.addCookies([
    {
      name: SESSION_COOKIE,
      value: "not-a-real-signed-value.garbage",
      url: baseURL!,
    },
  ]);

  const MAX_HOPS = 5;
  let hops = 0;
  let response = await context.request.get(new URL("/agents", baseURL!).toString(), {
    maxRedirects: 0,
  });

  while ([301, 302, 303, 307, 308].includes(response.status()) && hops < MAX_HOPS) {
    const location = response.headers()["location"];
    expect(location, "redirect response must carry a Location header").toBeTruthy();
    hops += 1;
    response = await context.request.get(new URL(location!, baseURL!).toString(), {
      maxRedirects: 0,
    });
  }

  expect(hops, "forged cookie must be rejected in exactly one redirect hop, not a loop").toBe(1);
  expect(response.status()).toBeLessThan(300);
  expect(response.url()).toContain("/login");

  // Confirm the same holds for a real browser navigation, not just the raw HTTP layer.
  await page.goto("/agents");
  await expect(page).toHaveURL(/\/login/);
});
