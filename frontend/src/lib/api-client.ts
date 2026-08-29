import { cookies } from "next/headers";
import {
  ApiError,
  ApiErrorEnvelope,
  ApiUnreachableError,
  Agent,
  AgentConfigVersion,
  AgentConfigVersionSummary,
  AgentStorageSummary,
  AuthMeResponse,
  DraftConfigDefaults,
  IngestionJob,
  KnowledgeSource,
  KnowledgeSourceVersion,
  PaginatedAgents,
  PaginatedSources,
  QAPair,
  RetrievalChunk,
  SourceVersionPreview,
  WorkspaceStorageSummary,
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

// §17/§12.3: upload calls carry a `multipart/form-data` body, so they must NOT go through
// `request()`/`rawRequest()` — those hardcode `"Content-Type": "application/json"` (line ~62
// above), which would send a boundary-less content type and break the backend's multipart
// parser. `fetch` sets its own `Content-Type: multipart/form-data; boundary=...` header when
// given a `FormData` body and none is supplied here, so this helper must not set one either.
// Reuses `sessionCookieHeader()` and the same `ApiError` construction as `request()` above —
// single source of truth for envelope handling.
async function multipartRequest<T>(
  path: string,
  method: "POST" | "PUT",
  formData: FormData,
): Promise<T> {
  const cookieHeader = await sessionCookieHeader();
  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl()}${path}`, {
      method,
      body: formData,
      headers: { ...cookieHeader },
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

export interface DraftConfigInput {
  instructions: string;
  model_id: string;
  temperature: number;
  guardrails: Record<string, unknown>;
  reason?: string;
}

// --- Knowledge (docs/specs/phase2-contracts.md §6) input shapes ----------------------------
// Mirror CreateSourceBody/UpdateSourceBody in src/enterprise_support_agent/api/routes/
// knowledge.py exactly: a text source carries `content`, a qa source carries `qa`, never both.

export interface CreateSourceInput {
  source_type: "text" | "qa";
  title: string;
  content?: string;
  qa?: QAPair[];
  reason?: string;
}

export interface UpdateSourceInput {
  title?: string;
  content?: string;
  qa?: QAPair[];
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

  // --- Knowledge sources (phase2-contracts.md §6) ---
  // Paging amendment (§6.1) mirrors listAgents verbatim: no params -> every row, no `total`;
  // `limit`/`offset` -> a bounded window plus `total`.
  listSources: (workspaceId: string, agentId: string, page?: { limit: number; offset: number }) => {
    const query = page ? `?limit=${page.limit}&offset=${page.offset}` : "";
    return request<PaginatedSources>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/sources${query}`,
    );
  },
  createSource: (workspaceId: string, agentId: string, input: CreateSourceInput) =>
    request<{ source: KnowledgeSource }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/sources`,
      { method: "POST", ...json(input) },
    ),
  getSource: (workspaceId: string, agentId: string, sourceId: string) =>
    request<{ source: KnowledgeSource; versions: KnowledgeSourceVersion[] }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/sources/${sourceId}`,
    ),
  // §1 "Edit = new version": a non-empty `content`/`qa` here appends SourceVersion N+1 on the
  // backend; a title-only call updates the row in place. Never both content and qa together —
  // the backend 422s on that combination, this client does not pre-guard it (knowledge-form.ts
  // is where the fail-fast client-side check lives, per its own docstring).
  updateSource: (workspaceId: string, agentId: string, sourceId: string, input: UpdateSourceInput) =>
    request<{ source: KnowledgeSource }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/sources/${sourceId}`,
      { method: "PUT", ...json(input) },
    ),
  // DELETE tombstones (disabled_at set), never a hard delete (§1). 409 if already disabled.
  disableSource: (workspaceId: string, agentId: string, sourceId: string, reason?: string) =>
    request<{ source: KnowledgeSource }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/sources/${sourceId}`,
      { method: "DELETE", ...json(reason ? { reason } : {}) },
    ),
  // §2: slice 1's inline runner executes synchronously inside this request — the response
  // already carries the job's terminal status (succeeded/failed) even though the route
  // returns 202. Callers still poll getJob() to terminal because the contract is 202+poll
  // (a future async runner swaps the adapter, not this shape).
  trainSource: (workspaceId: string, agentId: string, sourceId: string, reason?: string) =>
    request<{ job: IngestionJob }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/sources/${sourceId}/train`,
      { method: "POST", ...json(reason ? { reason } : {}) },
    ),
  getJob: (workspaceId: string, agentId: string, jobId: string) =>
    request<{ job: IngestionJob }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/jobs/${jobId}`,
    ),
  // §4: read-only, side-effect free. `limit` omitted -> backend default (10); out-of-range
  // 1..KNOWLEDGE_PREVIEW_MAX_LIMIT rejects with 422, this client never clamps.
  retrievalPreview: (workspaceId: string, agentId: string, query: string, limit?: number) =>
    request<{ chunks: RetrievalChunk[] }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/retrieval-preview`,
      { method: "POST", ...json(limit != null ? { query, limit } : { query }) },
    ),

  // --- File product journey (phase2-contracts.md §17) ---
  // §17.1: read-only, side-effect free (no revalidatePath at the call site either — see
  // sourceVersionPreviewAction). `which` is passed through verbatim; the backend, not this
  // client, is the single place that validates it against the enum (422) or resolves the
  // "no fallback to latest" rule (409) — see §17.2.
  sourceVersionPreview: (workspaceId: string, agentId: string, sourceId: string, which: "latest" | "active") =>
    request<SourceVersionPreview>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/sources/${sourceId}/preview?which=${which}`,
    ),
  // §12.3: POST creates a new file source (201, version 1); the caller supplies `formData`
  // with a `title` field and a `file` part. Multipart, so this goes through
  // `multipartRequest`, not `request`.
  uploadSource: (workspaceId: string, agentId: string, formData: FormData) =>
    multipartRequest<{ source: KnowledgeSource }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/sources/upload`,
      "POST",
      formData,
    ),
  // §12.3: PUT appends version N+1 to an existing file source (200); `formData` carries only
  // the `file` part (no `title` — §1's edit rules).
  uploadSourceVersion: (workspaceId: string, agentId: string, sourceId: string, formData: FormData) =>
    multipartRequest<{ source: KnowledgeSource }>(
      `/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/sources/${sourceId}/upload`,
      "PUT",
      formData,
    ),
  // §12.7 agent scope (viewer+): finalized-only storage for this agent.
  agentStorage: (workspaceId: string, agentId: string) =>
    request<AgentStorageSummary>(`/api/v1/workspaces/${workspaceId}/agents/${agentId}/knowledge/storage`),
  // §12.7 workspace scope (admin+): workspace totals plus a per-agent breakdown.
  workspaceStorage: (workspaceId: string) =>
    request<WorkspaceStorageSummary>(`/api/v1/workspaces/${workspaceId}/storage`),
};
