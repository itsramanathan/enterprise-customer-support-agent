import { afterEach, describe, expect, it, vi } from "vitest";

const getMeMock = vi.fn();
vi.mock("./api-client", () => ({
  apiClient: { getMe: () => getMeMock() },
}));

describe("getCurrentWorkspace", () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("resolves the caller's first workspace membership from /auth/me", async () => {
    getMeMock.mockResolvedValue({
      user: { id: "u1", email: "a@acme.com" },
      workspaces: [
        { id: "ws-1", name: "Acme", role: "editor" },
        { id: "ws-2", name: "Other", role: "viewer" },
      ],
    });

    const { getCurrentWorkspace } = await import("./workspace");
    const workspace = await getCurrentWorkspace();

    expect(workspace).toEqual({ id: "ws-1", name: "Acme", role: "editor" });
  });

  it("throws NoWorkspaceMembershipError when the caller has no memberships", async () => {
    getMeMock.mockResolvedValue({ user: { id: "u1", email: "a@acme.com" }, workspaces: [] });

    const { getCurrentWorkspace, NoWorkspaceMembershipError } = await import("./workspace");
    await expect(getCurrentWorkspace()).rejects.toBeInstanceOf(NoWorkspaceMembershipError);
  });
});
