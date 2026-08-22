import { describe, expect, it } from "vitest";
import { resolveDraftConfig } from "./draft-config";
import { AgentConfigVersion } from "./types";

function makeActive(overrides: Partial<AgentConfigVersion> = {}): AgentConfigVersion {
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

describe("resolveDraftConfig", () => {
  it("returns the draft unchanged when the backend already has one", () => {
    const draft = makeActive({ id: "c2", status: "draft", published_at: null, version_number: 4 });
    const active = makeActive();

    expect(resolveDraftConfig(draft, active, { agentId: "agent-1", workspaceId: "ws-1" })).toBe(draft);
  });

  it("seeds from the active published version when config/draft returns null and one exists (§6 fork-on-publish default)", () => {
    const active = makeActive();

    const seeded = resolveDraftConfig(null, active, { agentId: "agent-1", workspaceId: "ws-1" });

    expect(seeded.instructions).toBe(active.instructions);
    expect(seeded.model_id).toBe(active.model_id);
    expect(seeded.temperature).toBe(active.temperature);
    expect(seeded.guardrails).toEqual(active.guardrails);
    expect(seeded.status).toBe("draft");
    expect(seeded.published_at).toBeNull();
  });

  it("seeds from the §4 contract defaults when there is no draft and nothing has ever been published", () => {
    const seeded = resolveDraftConfig(null, null, { agentId: "agent-1", workspaceId: "ws-1" });

    expect(seeded.agent_id).toBe("agent-1");
    expect(seeded.workspace_id).toBe("ws-1");
    expect(seeded.instructions).toBe("");
    expect(seeded.temperature).toBe(0.2);
    expect(seeded.guardrails).toEqual({});
    expect(seeded.status).toBe("draft");
  });
});
