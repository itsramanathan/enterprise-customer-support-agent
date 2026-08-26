import { cookies } from "next/headers";
import {
  ApiError,
  ApiErrorEnvelope,
  ApiUnreachableError,
  Agent,
  AgentConfigVersion,
  AgentConfigVersionSummary,
  AuthMeResponse,
  DraftConfigDefaults,
  PaginatedAgents,
} from "./types";
import { SESSION_COOKIE } from "./auth/session-cookie";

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

// Phase 1 (docs/specs/phase1-contracts.md §0/§6): the backend owns identity, so every
// workspace-scoped call must forward the caller's session cookie — Node's server-side fetch
// does not automatically forward the incoming browser request's cookies the way a browser
// fetch would. `cookies()` only resolves inside a Next.js request scope (a server component,
// route handler, or server action); outside one it throws, and that must degrade to "send no
// cookie" rather than crash the caller (e.g. build-time analysis, or a stray unit test).
async function sessionCookieHeader(): Promise<Record<string, string>> {
  try {
    const store = await cookies();
    const raw = store.get(SESSION_COOKIE)?.value;
    return raw ? { Cookie: `${SESSION_COOKIE}=${raw}` } : {};
  } catch {
    return {};
  }
}

async function rawRequest(path: string, init?: RequestInit): Promise<Response> {
  const cookieHeader = await sessionCookieHeader();
  try {
    return await fetch(`${apiBaseUrl()}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...cookieHeader, ...init?.headers },
      cache: "no-store",
    });
  } catch (cause) {
    throw new ApiUnreachableError(cause);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await rawRequest(path, init);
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

function json(body: unknown): RequestInit {
  return { body: JSON.stringify(body) };
}

export interface DraftConfigInput {
  instructions: string;
  model_id: string;
  temperature: number;
  guardrails: Record<string, unknown>;
  reason?: string;
}

export const apiClient = {
  health: () => request<{ status: string }>("/health"),

  // --- Auth (§6) ---
  getMe: () => request<AuthMeResponse>("/api/v1/auth/me"),
  // Login and logout are NOT proxied through this shared `request` helper by their callers —
  // they need the raw Response to relay the backend's Set-Cookie header to the browser. See
  // frontend/src/app/api/session/route.ts.
  loginRaw: (email: string, secret?: string) =>
    rawRequest("/api/v1/auth/login", { method: "POST", ...json({ email, secret }) }),
  logoutRaw: () => rawRequest("/api/v1/auth/logout", { method: "POST" }),

  // --- Workspaces ---
  listWorkspaces: () =>
    request<{ workspaces: AuthMeResponse["workspaces"] }>("/api/v1/workspaces"),

  // --- Agents ---
  // Phase 1 §6 amendment (docs/specs/phase1-contracts.md §6.1): `limit`/`offset` are
  // additive query params — omitting `page` keeps the pre-fix `{agents}` shape (typed as
  // `PaginatedAgents` here too since `total` is optional-shaped by callers that don't read
  // it), passing them returns a bounded window plus `total` for the pager.
  listAgents: (workspaceId: string, page?: { limit: number; offset: number }) => {
    const query = page ? `?limit=${page.limit}&offset=${page.offset}` : "";
    return request<PaginatedAgents>(`/api/v1/workspaces/${workspaceId}/agents${query}`);
  },
  getAgent: (workspaceId: string, agentId: string) =>
    request<{ agent: Agent }>(`/api/v1/workspaces/${workspaceId}/agents/${agentId}`),
  createAgent: (workspaceId: string, name: string, reason?: string) =>
    request<{ agent: Agent }>(`/api/v1/workspaces/${workspaceId}/agents`, {
      method: "POST",
      ...json(reason ? { name, reason } : { name }),
    }),
  renameAgent: (workspaceId: string, agentId: string, name: string, reason?: string) =>
    request<{ agent: Agent }>(`/api/v1/workspaces/${workspaceId}/agents/${agentId}`, {
      method: "PATCH",
      ...json(reason ? { name, reason } : { name }),
    }),
  archiveAgent: (workspaceId: string, agentId: string, reason?: string) =>
    request<{ agent: Agent }>(`/api/v1/workspaces/${workspaceId}/agents/${agentId}`, {
      method: "PATCH",
      ...json(reason ? { status: "archived", reason } : { status: "archived" }),
    }),
  restoreAgent: (workspaceId: string, agentId: string, reason?: string) =>
    request<{ agent: Agent }>(`/api/v1/workspaces/${workspaceId}/agents/${agentId}`, {
      method: "PATCH",
      ...json(reason ? { status: "draft", reason } : { status: "draft" }),
    }),
  duplicateAgent: (workspaceId: string, agentId: string, name?: string, reason?: string) =>
    request<{ agent: Agent }>(`/api/v1/workspaces/${workspaceId}/agents/${agentId}/duplicate`, {
      method: "POST",
      ...json({ ...(name ? { name } : {}), ...(reason ? { reason } : {}) }),
    }),

  // --- Agent config versioning (§4) ---
  // Deliberately keeps returning the ACTIVE PUBLISHED version — never the draft. This is
  // what "no effect until published" means, and it is what the Playground/production
  // surfaces must display.
  getAgentConfig: (workspaceId: string, agentId: string) =>
    request<{ config: AgentConfigVersion | null }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/config`,
    ),
  // Returns {config: null, defaults: {...}} when the agent has no draft row yet — a read
  // must not write, so this never materializes one. `defaults` is always backend-supplied
  // (never fabricated here — see src/lib/draft-config.ts). PUT below is what actually
  // creates a draft.
  getDraftConfig: (workspaceId: string, agentId: string) =>
    request<{ config: AgentConfigVersion | null; defaults: DraftConfigDefaults }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/config/draft`,
    ),
  putDraftConfig: (workspaceId: string, agentId: string, input: DraftConfigInput) =>
    request<{ config: AgentConfigVersion }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/config/draft`,
      { method: "PUT", ...json(input) },
    ),
  publishConfig: (workspaceId: string, agentId: string, reason?: string) =>
    request<{ config: AgentConfigVersion }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/config/publish`,
      { method: "POST", ...json(reason ? { reason } : {}) },
    ),
  listVersions: (workspaceId: string, agentId: string) =>
    request<{ versions: AgentConfigVersionSummary[] }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/config/versions`,
    ),
};
