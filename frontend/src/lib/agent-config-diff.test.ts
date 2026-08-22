import { describe, expect, it } from "vitest";
import { hasUnpublishedChanges } from "./agent-config-diff";
import { AgentConfigVersion } from "./types";

function makeConfig(overrides: Partial<AgentConfigVersion> = {}): AgentConfigVersion {
  return {
    id: "c1",
    workspace_id: "ws-1",
    agent_id: "agent-1",
    version_number: 1,
    status: "published",
    instructions: "Be helpful.",
    model_id: "claude-sonnet-5",
    temperature: 0.2,
    guardrails: {},
    created_by: "u1",
    created_at: "2026-01-01T00:00:00Z",
    published_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

describe("hasUnpublishedChanges", () => {
  it("is true when there is no active published version yet", () => {
    const draft = makeConfig({ status: "draft", published_at: null });
    expect(hasUnpublishedChanges(draft, null)).toBe(true);
  });

  it("is false when the draft's content exactly matches the active published version", () => {
    const active = makeConfig();
    const draft = makeConfig({ id: "c2", status: "draft", version_number: 2, published_at: null });
    expect(hasUnpublishedChanges(draft, active)).toBe(false);
  });

  it("is true when instructions differ from the active published version", () => {
    const active = makeConfig();
    const draft = makeConfig({
      id: "c2",
      status: "draft",
      version_number: 2,
      published_at: null,
      instructions: "Be terse.",
    });
    expect(hasUnpublishedChanges(draft, active)).toBe(true);
  });

  it("is true when temperature or guardrails differ, even with identical instructions", () => {
    const active = makeConfig();
    const draftTemp = makeConfig({ id: "c2", status: "draft", published_at: null, temperature: 0.5 });
    const draftGuardrails = makeConfig({
      id: "c3",
      status: "draft",
      published_at: null,
      guardrails: { block_pii: true },
    });
    expect(hasUnpublishedChanges(draftTemp, active)).toBe(true);
    expect(hasUnpublishedChanges(draftGuardrails, active)).toBe(true);
  });
});
