import { ApiError, ApiErrorEnvelope, ApiUnreachableError, Agent, AgentConfigVersion } from "./types";

// Base URL always comes from environment configuration — never hardcoded, per §5 and §8.
// Deliberately NOT a NEXT_PUBLIC_* var: every caller of this client is a server component or
// route handler (never shipped to the browser bundle), so this is read fresh from
// process.env at request time in the Node server process, not inlined at build time. That
// matters under Docker Compose, where the API's in-network hostname (e.g. http://app:8000)
// is only known at container start, not at image build time.
function apiBaseUrl(): string {
  return process.env.API_BASE_URL ?? "http://localhost:8000";
}

function isErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  return (
    typeof value === "object" &&
    value !== null &&
    "code" in value &&
    "message" in value &&
    "request_id" in value
  );
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl()}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...init?.headers },
      cache: "no-store",
    });
  } catch (cause) {
    throw new ApiUnreachableError(cause);
  }

  const body = await response.json().catch(() => null);

  if (!response.ok) {
    if (isErrorEnvelope(body)) {
      throw new ApiError(body, response.status);
    }
    throw new ApiError(
      {
        code: "unknown_error",
        message: `The API returned status ${response.status} without a recognized error envelope.`,
        request_id: response.headers.get("x-request-id") ?? "unknown",
      },
      response.status,
    );
  }

  return body as T;
}

export const apiClient = {
  health: () => request<{ status: string }>("/health"),
  listAgents: (workspaceId: string) =>
    request<{ agents: Agent[] }>(`/api/v1/workspaces/${workspaceId}/agents`),
  getAgent: (workspaceId: string, agentId: string) =>
    request<{ agent: Agent }>(`/api/v1/workspaces/${workspaceId}/agents/${agentId}`),
  getAgentConfig: (workspaceId: string, agentId: string) =>
    request<{ config: AgentConfigVersion | null }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/config`,
    ),
};
