import { test, expect } from "../fixtures";
import { signIn } from "./helpers";

// Adversarial browser floor for the publish surface (docs/harness-fix-plan.md M8, Problem 2).
// The existing specs (config-versioning.spec.ts, agents-list.spec.ts, ...) are all happy-path.
// This is a FIXED TRIO, not a full alternate-orders x roles x viewport x keyboard matrix — the
// plan explicitly rejects building that at this maturity (see §5 "What NOT to build"). Each
// test creates its own agent, per the fixture-ownership rule Problem 1 establishes.

test.describe("adversarial: publish surface", () => {
  // 1. Dirty client state: edit the instructions form WITHOUT saving, then publish. Publishing
  // the unsaved, currently-displayed value as though it had been reviewed would be a real
  // defect. Actual behavior (observed): the Publish button reads from the last-SAVED draft on
  // the backend, not the live form state — handlePublish (InstructionsForm.tsx) calls
  // publishDraftAction(agentId) with no form payload at all. So an unsaved edit is silently
  // NOT published; what goes live is whatever was last saved. That's the right behavior, but
  // nothing previously asserted it, so a regression (e.g. publish starts sending live form
  // state) would ship unnoticed. Assert it here via the model id field (Playground Overview
  // shows model_id, not instructions, so this is the field that lets the test tell "saved" and
  // "unsaved" content apart from the served side).
  test("publishing with an unsaved edit in the form publishes the last-saved draft, not the dirty value", async ({
    page,
    agents,
  }) => {
    await signIn(page);
    const { id, href } = await agents.create("QA dirty-state");

    await page.goto(`${href}/build/instructions`);
    const modelInput = page.getByLabel("Model");
    const saveButton = page.getByRole("button", { name: "Save draft" });
    const publishButton = page.getByRole("button", { name: "Publish" });
    const dirtyBadge = page.locator(".instructions-form__badge--dirty");

    // Save a draft with model "saved-model" — this is what SHOULD end up live.
    await modelInput.fill("saved-model");
    await expect(saveButton).toBeEnabled();
    await saveButton.click();
    await expect(page.locator(".instructions-form__notice")).toHaveText(
      "Draft saved. This has not changed what is live.",
    );

    // Now dirty the form with a DIFFERENT, unsaved value.
    await modelInput.fill("unsaved-dirty-model");
    await expect(dirtyBadge).toBeVisible();
    await expect(dirtyBadge).toHaveText("Unsaved changes");

    // Publish while dirty. The button is enabled (isDirty bypasses the !unpublished guard in
    // InstructionsForm.tsx) — this itself is worth pinning: a form that silently disabled
    // Publish while dirty would be a different, also-legitimate design, but it isn't what
    // ships today.
    await expect(publishButton).toBeEnabled();
    await publishButton.click();
    await expect(page.locator(".instructions-form__notice")).toHaveText("Published. This is now live.");

    // The dirty badge must still read "Unsaved changes" after publish — publish does not
    // silently adopt the live form value as "saved".
    await expect(dirtyBadge).toBeVisible();
    await expect(dirtyBadge).toHaveText("Unsaved changes");
    await expect(modelInput).toHaveValue("unsaved-dirty-model");

    // What the user actually gets: Playground Overview (the real served-config surface) must
    // show the SAVED model, never the dirty one.
    const overview = await page.goto(`/agents/${id}/playground/overview`);
    expect(overview?.ok()).toBeTruthy();
    await expect(page.locator("dl.agent-card")).toContainText("saved-model");
    await expect(page.locator("dl.agent-card")).not.toContainText("unsaved-dirty-model");
  });

  // 2. Alternate valid order: publish -> dirty edit -> navigate away mid-edit -> return. The
  // active-version banner must never lie: it must still say v1 when the builder comes back,
  // and the discarded unsaved edit must not have leaked into what's live or what's shown.
  test("navigating away mid-edit and back never lies about the active published version", async ({
    page,
    agents,
  }) => {
    await signIn(page);
    const { href } = await agents.create("QA alt-order");

    await page.goto(`${href}/build/instructions`);
    const modelInput = page.getByLabel("Model");
    const saveButton = page.getByRole("button", { name: "Save draft" });
    const publishButton = page.getByRole("button", { name: "Publish" });
    const activeBadge = page.locator(".instructions-form__badge--active");

    await expect(activeBadge).toHaveText("Active published: none yet");

    await modelInput.fill("model-v1");
    await saveButton.click();
    await expect(page.locator(".instructions-form__notice")).toHaveText(
      "Draft saved. This has not changed what is live.",
    );
    await publishButton.click();
    await expect(page.locator(".instructions-form__notice")).toHaveText("Published. This is now live.");
    await expect(activeBadge).toHaveText("Active published: v1");

    // Dirty the form, then leave WITHOUT saving.
    await modelInput.fill("model-abandoned-edit");
    await expect(page.locator(".instructions-form__badge--dirty")).toBeVisible();
    await page.goto("/agents");

    // Return: the banner must show v1 (still true), and the abandoned edit must be gone from
    // the form — not silently retained client-side, not silently published.
    await page.goto(`${href}/build/instructions`);
    await expect(activeBadge).toHaveText("Active published: v1");
    await expect(modelInput).toHaveValue("model-v1");
    await expect(page.locator(".instructions-form__badge--dirty")).toHaveCount(0);

    // Continue the lifecycle: a real edit + publish still moves the banner correctly, proving
    // the earlier "no move" wasn't the banner being stuck.
    await modelInput.fill("model-v2");
    await saveButton.click();
    await expect(page.locator(".instructions-form__notice")).toHaveText(
      "Draft saved. This has not changed what is live.",
    );
    await expect(activeBadge).toHaveText("Active published: v1");
    await publishButton.click();
    await expect(page.locator(".instructions-form__notice")).toHaveText("Published. This is now live.");
    await expect(activeBadge).toHaveText("Active published: v2");
  });

  // 3. A production-impacting confirmation: archive an agent that has a published version, and
  // check what the UI says about "what is live" afterward, on both surfaces that claim to know.
  //
  // FINDING (reported, not fixed here — frontend/src is out of this unit's ownership and
  // slice3-frontend owns it concurrently): the two surfaces DISAGREE. The agents list card
  // (frontend/src/app/(dashboard)/agents/page.tsx) renders `agent.active_version_number` as
  // "Live: vN" regardless of `agent.status`, so an archived agent with a formerly-published
  // version still reads "Live: v1". Playground Overview, which reads the real served config
  // (GET .../config), correctly shows "No published configuration" for the same agent — an
  // An earlier version of this test found the two surfaces disagreeing: the agents-list card
  // rendered `active_version_number` regardless of `status`, so an archived agent that had
  // been published still read "Live: v1" — a real misrepresentation, since Playground Overview
  // (the actual served-config surface) correctly showed nothing was live. Fixed via
  // frontend/src/lib/agent-status-display.ts::describeAgentLiveStatus (commits d633513/4f1c864),
  // the single place that decision is now made: "Live: vN" requires `status === "published"`;
  // an archived agent with a surviving active_version_id (kept so restore can bring it back
  // exactly as it was, per §4) reads "Archived (was vN)" instead. This test now asserts the
  // fixed contract: the card must not claim anything is live for an archived agent, and both
  // surfaces must agree.
  test("archiving a published agent: the agents-list card and Playground Overview agree nothing is live", async ({
    page,
    agents,
  }) => {
    await signIn(page);
    const { id, href } = await agents.create("QA archive-confirm");

    await page.goto(`${href}/build/instructions`);
    await page.getByLabel("Model").fill("archive-target-model");
    await page.getByRole("button", { name: "Save draft" }).click();
    await expect(page.locator(".instructions-form__notice")).toHaveText(
      "Draft saved. This has not changed what is live.",
    );
    await page.getByRole("button", { name: "Publish" }).click();
    await expect(page.locator(".instructions-form__notice")).toHaveText("Published. This is now live.");

    // Archive it from the agents list.
    await page.goto("/agents");
    const row = page.locator("li", { has: page.locator(`a.agent-card[href="${href}"]`) });
    await row.getByRole("button", { name: "Archive" }).click();

    // Archiving is production-impacting for a published agent (spec §3's amended role matrix
    // admin-gates this) and AgentRowActions hides all further mutation controls once archived
    // — confirm the UI reflects the terminal state and offers no further action on this row.
    await expect(row.locator(".agent-card__status")).toHaveText("archived");
    await expect(row.getByRole("button", { name: "Archive" })).toHaveCount(0);
    await expect(row.getByRole("button", { name: "Rename" })).toHaveCount(0);

    // The card must not claim anything is live: it shows the version was once published, not
    // that it still is.
    await expect(row.locator(".agent-card__version")).toHaveText("Archived (was v1)");
    await expect(row.locator(".agent-card__version")).not.toContainText("Live");

    // The real served-config surface agrees: nothing is actually live.
    const overview = await page.goto(`/agents/${id}/playground/overview`);
    expect(overview?.ok()).toBeTruthy();
    await expect(page.getByText("No published configuration")).toBeVisible();
  });
});
