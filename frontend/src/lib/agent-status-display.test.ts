import { describe, expect, it } from "vitest";
import { describeAgentLiveStatus } from "./agent-status-display";

describe("describeAgentLiveStatus", () => {
  it("says Live: vN for a published agent with an active version", () => {
    expect(describeAgentLiveStatus({ status: "published", active_version_number: 3 })).toBe(
      "Live: v3",
    );
  });

  it("says Not published for a draft agent with no active version", () => {
    expect(describeAgentLiveStatus({ status: "draft", active_version_number: null })).toBe(
      "Not published",
    );
  });

  // The defect: archiving deliberately keeps active_version_id (and therefore
  // active_version_number) on the row so restore can bring the agent back exactly as it was
  // (docs/specs/phase1-contracts.md §4). That pointer surviving must never be read as "this
  // is what's live" — an archived agent serves nothing.
  it("says Archived (was vN), not Live: vN, for an archived agent that still carries a version pointer", () => {
    expect(describeAgentLiveStatus({ status: "archived", active_version_number: 1 })).toBe(
      "Archived (was v1)",
    );
  });

  it("says Archived for an archived agent that was never published", () => {
    expect(describeAgentLiveStatus({ status: "archived", active_version_number: null })).toBe(
      "Archived",
    );
  });

  // Defensive: per §4 status derives from active_version_id (draft when null, published when
  // set, unless explicitly archived), so a draft carrying a non-null version shouldn't occur
  // — but this must still never render "Live" for a non-published status.
  it("never renders Live: vN for a non-published status, even if active_version_number is set", () => {
    expect(describeAgentLiveStatus({ status: "draft", active_version_number: 2 })).not.toMatch(
      /^Live:/,
    );
  });
});
