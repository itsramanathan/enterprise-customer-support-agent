import { test, expect } from "@playwright/test";
import { signIn, createAgent } from "./helpers";

// Guards against the collapsed-card regression: the card rendered at ~40px wide with its
// text overflowing outside the box and "Draft" clipped to "ft". Text-presence assertions
// alone passed while that was broken, so this test asserts computed layout geometry too.
//
// Creates its own agent rather than reading the seeded Demo Agent: this test asserts a
// specific status ("draft"), and the seeded row is mutable shared state — any other test run,
// or a human clicking Publish in the UI, changes it with no code change (this is the exact
// failure that made INV-QA-0001's proof non-reproducible). A freshly created agent always
// starts "draft" with nothing published (backend default), so this spec owns the fact it
// asserts and is safe to run repeatedly against a database another run already touched.
test("a freshly created agent card renders with correct text and non-collapsed layout", async ({ page }) => {
  await signIn(page);
  const { href } = await createAgent(page, "QA layout");

  const card = page.locator("li", { has: page.locator(`a.agent-card[href="${href}"]`) });
  await expect(card).toBeVisible();

  const name = card.locator(".agent-card__name");
  const status = card.locator(".agent-card__status");
  await expect(status).toHaveText("draft");

  // The grid column is minmax(220px, 1fr) — a healthy card is close to that, not a ~40px sliver.
  const cardBox = await card.locator(".agent-card").boundingBox();
  expect(cardBox).not.toBeNull();
  expect(cardBox!.width).toBeGreaterThan(150);

  // Text must sit inside the card's own box, not overflow past its right edge.
  const nameBox = await name.boundingBox();
  const statusBox = await status.boundingBox();
  expect(nameBox).not.toBeNull();
  expect(statusBox).not.toBeNull();
  expect(nameBox!.x + nameBox!.width).toBeLessThanOrEqual(cardBox!.x + cardBox!.width + 1);
  expect(statusBox!.x + statusBox!.width).toBeLessThanOrEqual(cardBox!.x + cardBox!.width + 1);
});
