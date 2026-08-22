import { test, expect } from "@playwright/test";
import { signIn, SEEDED_AGENT_NAME, SEEDED_AGENT_STATUS } from "./helpers";

// Guards against the collapsed-card regression: the card rendered at ~40px wide with its
// text overflowing outside the box and "Draft" clipped to "ft". Text-presence assertions
// alone passed while that was broken, so this test asserts computed layout geometry too.
test("seeded agent card renders with correct text and non-collapsed layout", async ({ page }) => {
  await signIn(page);

  const card = page.locator("li", { has: page.locator(".agent-card__name", { hasText: SEEDED_AGENT_NAME }) });
  await expect(card).toBeVisible();

  const name = card.locator(".agent-card__name");
  const status = card.locator(".agent-card__status");
  await expect(name).toHaveText(SEEDED_AGENT_NAME);
  await expect(status).toHaveText(SEEDED_AGENT_STATUS);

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
