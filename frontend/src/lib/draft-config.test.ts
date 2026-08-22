import { describe, expect, it } from "vitest";
import { resolveDraftConfig } from "./draft-config";
import { AgentConfigVersion, DraftConfigDefaults } from "./types";

function makeConfig(overrides: Partial<AgentConfigVersion> = {}): AgentConfigVersion {
  return {
    id: "c1",
    workspace_id: "ws-1",
    agent_id: "agent-1",
    version_number: 3,
    status: "published",
    instructions: "Be helpful.",
    model_id: "claude-sonnet-5",
    temperature: 0.4,
    guardrails: { block_pii: true },
    created_by: "u1",
    created_at: "2026-01-01T00:00:00Z",
    published_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

const DEFAULTS: DraftConfigDefaults = {
  instructions: "Be helpful.",
  model_id: "claude-sonnet-5",
  temperature: 0.4,
  guardrails: { block_pii: true },
};

describe("resolveDraftConfig", () => {
  it("returns the draft unchanged when the backend already has one", () => {
    const draft = makeConfig({ id: "c2", status: "draft", published_at: null, version_number: 4 });

    expect(resolveDraftConfig(draft, DEFAULTS, { agentId: "agent-1", workspaceId: "ws-1" })).toBe(draft);
  });

  // The backend always supplies `defaults` (docs/specs/phase1-contracts.md §6) — whether that
  // is forked from the active published version or the contract defaults is entirely the
  // backend's decision. The frontend just renders config ?? defaults; it never fabricates a
  // model_id or duplicates the temperature/guardrails defaults itself.
  it("seeds a draft-shaped record from the backend-supplied defaults when config/draft returns null", () => {
    const seeded = resolveDraftConfig(null, DEFAULTS, { agentId: "agent-1", workspaceId: "ws-1" });

    expect(seeded.agent_id).toBe("agent-1");
    expect(seeded.workspace_id).toBe("ws-1");
    expect(seeded.instructions).toBe(DEFAULTS.instructions);
    expect(seeded.model_id).toBe(DEFAULTS.model_id);
    expect(seeded.temperature).toBe(DEFAULTS.temperature);
    expect(seeded.guardrails).toEqual(DEFAULTS.guardrails);
    expect(seeded.status).toBe("draft");
    expect(seeded.published_at).toBeNull();
  });
});
