import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// api-client.ts reads the incoming request's session cookie via next/headers to forward it
// to the backend (docs/specs/phase1-contracts.md §6 — every workspace route is
// session-gated). next/headers only works inside a Next.js request scope, so it must be
// mocked here — this suite runs under plain Node (vitest.config.mts: environment "node").
const cookiesMock = vi.fn();
vi.mock("next/headers", () => ({
  cookies: () => cookiesMock(),
}));

describe("apiClient", () => {
  const originalFetch = global.fetch;
  const originalBaseUrl = process.env.API_BASE_URL;

  beforeEach(() => {
    process.env.API_BASE_URL = "http://backend.test";
    cookiesMock.mockResolvedValue({
      get: (name: string) => (name === "ecsa_session" ? { value: "signed-cookie-value" } : undefined),
    });
  });

  afterEach(() => {
    global.fetch = originalFetch;
    process.env.API_BASE_URL = originalBaseUrl;
    vi.clearAllMocks();
  });

  async function importClient() {
    const mod = await import("./api-client");
    return mod.apiClient;
  }

  it("forwards the ecsa_session cookie as a Cookie header on every request", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ agents: [] }), { status: 200 }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const apiClient = await importClient();
    await apiClient.listAgents("ws-1");

    const [, init] = fetchMock.mock.calls[0];
    const headers = new Headers(init.headers);
    expect(headers.get("cookie")).toBe("ecsa_session=signed-cookie-value");
  });

  it("degrades to no cookie header when called outside a request scope", async () => {
    cookiesMock.mockRejectedValue(new Error("no request scope"));
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ agents: [] }), { status: 200 }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const apiClient = await importClient();
    await expect(apiClient.listAgents("ws-1")).resolves.toEqual({ agents: [] });

    const [, init] = fetchMock.mock.calls[0];
    const headers = new Headers(init.headers);
    expect(headers.get("cookie")).toBeNull();
  });

  it("getMe calls GET /api/v1/auth/me", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ user: { id: "u1", email: "a@acme.com" }, workspaces: [] }), {
        status: 200,
      }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const apiClient = await importClient();
    const result = await apiClient.getMe();

    expect(fetchMock.mock.calls[0][0]).toBe("http://backend.test/api/v1/auth/me");
    expect(result.user.email).toBe("a@acme.com");
  });

  it("putDraftConfig PUTs to the draft endpoint with the config body", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ config: { id: "c1" } }), { status: 200 }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const apiClient = await importClient();
    await apiClient.putDraftConfig("ws-1", "agent-1", {
      instructions: "Be helpful.",
      model_id: "claude-sonnet-5",
      temperature: 0.2,
      guardrails: {},
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/config/draft");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body)).toEqual({
      instructions: "Be helpful.",
      model_id: "claude-sonnet-5",
      temperature: 0.2,
      guardrails: {},
    });
  });

  it("publishConfig POSTs to the publish endpoint", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ config: { id: "c1", status: "published" } }), { status: 200 }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const apiClient = await importClient();
    await apiClient.publishConfig("ws-1", "agent-1");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/config/publish");
    expect(init.method).toBe("POST");
  });

  it("createAgent POSTs {name} to the agents collection", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ agent: { id: "a1" } }), { status: 201 }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const apiClient = await importClient();
    await apiClient.createAgent("ws-1", "New agent");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://backend.test/api/v1/workspaces/ws-1/agents");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ name: "New agent" });
  });

  it("archiveAgent PATCHes status: archived", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ agent: { id: "a1", status: "archived" } }), { status: 200 }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const apiClient = await importClient();
    await apiClient.archiveAgent("ws-1", "a1");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://backend.test/api/v1/workspaces/ws-1/agents/a1");
    expect(init.method).toBe("PATCH");
    expect(JSON.parse(init.body)).toEqual({ status: "archived" });
  });

  it("propagates the API error envelope on a non-2xx response", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({ code: "not_found", message: "Agent not found", request_id: "req-1" }),
        { status: 404 },
      ),
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const apiClient = await importClient();
    await expect(apiClient.getAgent("ws-1", "missing")).rejects.toMatchObject({
      code: "not_found",
      status: 404,
    });
  });

  // --- Knowledge sources (docs/specs/phase2-contracts.md §6) ---
  describe("knowledge sources", () => {
    it("listSources GETs the sources collection with no query params by default", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ sources: [] }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      const result = await apiClient.listSources("ws-1", "agent-1");

      expect(fetchMock.mock.calls[0][0]).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources",
      );
      expect(result).toEqual({ sources: [] });
    });

    it("listSources adds limit/offset query params and reads total when paged", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ sources: [], total: 0 }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.listSources("ws-1", "agent-1", { limit: 20, offset: 40 });

      expect(fetchMock.mock.calls[0][0]).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources?limit=20&offset=40",
      );
    });

    it("createSource POSTs a text source body", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ source: { id: "s1" } }), { status: 201 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.createSource("ws-1", "agent-1", {
        source_type: "text",
        title: "Refund policy",
        content: "Refunds within 30 days.",
      });

      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources",
      );
      expect(init.method).toBe("POST");
      expect(JSON.parse(init.body)).toEqual({
        source_type: "text",
        title: "Refund policy",
        content: "Refunds within 30 days.",
      });
    });

    it("createSource POSTs a qa source body", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ source: { id: "s1" } }), { status: 201 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.createSource("ws-1", "agent-1", {
        source_type: "qa",
        title: "FAQ",
        qa: [{ question: "Refunds?", answer: "Within 30 days." }],
      });

      const [, init] = fetchMock.mock.calls[0];
      expect(JSON.parse(init.body)).toEqual({
        source_type: "qa",
        title: "FAQ",
        qa: [{ question: "Refunds?", answer: "Within 30 days." }],
      });
    });

    it("getSource GETs one source with its versions", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ source: { id: "s1" }, versions: [] }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      const result = await apiClient.getSource("ws-1", "agent-1", "s1");

      expect(fetchMock.mock.calls[0][0]).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources/s1",
      );
      expect(result).toEqual({ source: { id: "s1" }, versions: [] });
    });

    it("updateSource PUTs only the fields provided (title-only edit)", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ source: { id: "s1" } }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.updateSource("ws-1", "agent-1", "s1", { title: "New title" });

      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources/s1",
      );
      expect(init.method).toBe("PUT");
      expect(JSON.parse(init.body)).toEqual({ title: "New title" });
    });

    it("disableSource DELETEs the source with an optional reason body", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ source: { id: "s1", status: "disabled" } }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.disableSource("ws-1", "agent-1", "s1", "no longer accurate");

      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources/s1",
      );
      expect(init.method).toBe("DELETE");
      expect(JSON.parse(init.body)).toEqual({ reason: "no longer accurate" });
    });

    it("trainSource POSTs to the train endpoint and returns the job", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ job: { id: "job-1", status: "succeeded" } }), { status: 202 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      const result = await apiClient.trainSource("ws-1", "agent-1", "s1");

      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources/s1/train",
      );
      expect(init.method).toBe("POST");
      expect(result).toEqual({ job: { id: "job-1", status: "succeeded" } });
    });

    it("getJob GETs the job status endpoint", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ job: { id: "job-1", status: "running" } }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.getJob("ws-1", "agent-1", "job-1");

      expect(fetchMock.mock.calls[0][0]).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/jobs/job-1",
      );
    });

    it("retrievalPreview POSTs {query} without limit when omitted", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ chunks: [] }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.retrievalPreview("ws-1", "agent-1", "refund policy");

      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/retrieval-preview",
      );
      expect(JSON.parse(init.body)).toEqual({ query: "refund policy" });
    });

    it("retrievalPreview includes limit when provided", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ chunks: [] }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.retrievalPreview("ws-1", "agent-1", "refund policy", 5);

      const [, init] = fetchMock.mock.calls[0];
      expect(JSON.parse(init.body)).toEqual({ query: "refund policy", limit: 5 });
    });

    it("propagates a 409 conflict envelope (e.g. training a disabled source)", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            code: "conflict",
            message: "A disabled source cannot be trained.",
            request_id: "req-2",
          }),
          { status: 409 },
        ),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await expect(apiClient.trainSource("ws-1", "agent-1", "s1")).rejects.toMatchObject({
        code: "conflict",
        status: 409,
      });
    });

    it("propagates a 422 validation envelope (e.g. blank retrieval query)", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            code: "validation_error",
            message: "query must not be blank",
            request_id: "req-3",
          }),
          { status: 422 },
        ),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await expect(apiClient.retrievalPreview("ws-1", "agent-1", "")).rejects.toMatchObject({
        code: "validation_error",
        status: 422,
      });
    });

    // --- URL source journey (TASK-0016 §16) --------------------------------------------

    const CRAWL_CONFIG = {
      seed_urls: ["https://example.com/"],
      sitemap_urls: [],
      allowed_domains: ["example.com"],
      path_rules: { allow: [], deny: [] },
      max_pages: 50,
      max_depth: 2,
      allowed_ports: [],
      schedule_enabled: false,
      schedule_hours: 24 as const,
    };

    it("createSource POSTs a url source body carrying crawl_config in the SAME request", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ source: { id: "s1" } }), { status: 201 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.createSource("ws-1", "agent-1", {
        source_type: "url",
        title: "Docs site",
        crawl_config: CRAWL_CONFIG,
      });

      const [, init] = fetchMock.mock.calls[0];
      expect(JSON.parse(init.body)).toEqual({
        source_type: "url",
        title: "Docs site",
        crawl_config: CRAWL_CONFIG,
      });
    });

    it("updateSource PUTs a crawl_config-only body (no content/qa)", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ source: { id: "s1" } }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.updateSource("ws-1", "agent-1", "s1", { crawl_config: CRAWL_CONFIG });

      const [, init] = fetchMock.mock.calls[0];
      expect(JSON.parse(init.body)).toEqual({ crawl_config: CRAWL_CONFIG });
    });

    it("getSource parses the url block back (crawl_config + sync_state)", async () => {
      const urlBlock = {
        crawl_config: CRAWL_CONFIG,
        sync_state: {
          last_synced_at: "2026-08-30T10:00:00Z",
          next_sync_at: null,
          last_sync_error: null,
          page_count: 12,
          tombstoned_count: 0,
        },
      };
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({ source: { id: "s1", source_type: "url", url: urlBlock }, versions: [] }),
          { status: 200 },
        ),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      const result = await apiClient.getSource("ws-1", "agent-1", "s1");

      expect(result.source.url).toEqual(urlBlock);
    });

    it("listSources adds q/source_type/status filters as query params", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ sources: [] }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.listSources("ws-1", "agent-1", undefined, {
        q: "refund",
        source_type: "url",
        status: "active",
      });

      expect(fetchMock.mock.calls[0][0]).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources?q=refund&source_type=url&status=active",
      );
    });

    it("enableSource POSTs to the enable endpoint with an optional reason body", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ source: { id: "s1" } }), { status: 200 }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      await apiClient.enableSource("ws-1", "agent-1", "s1", "re-enabling");

      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources/s1/enable",
      );
      expect(init.method).toBe("POST");
      expect(JSON.parse(init.body)).toEqual({ reason: "re-enabling" });
    });

    it("bulkSourceAction POSTs ids/action/reason to the bulk endpoint", async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ results: [{ id: "s1", status: "queued", job_id: "job-1" }] }), {
          status: 200,
        }),
      );
      global.fetch = fetchMock as unknown as typeof fetch;

      const apiClient = await importClient();
      const result = await apiClient.bulkSourceAction(
        "ws-1",
        "agent-1",
        ["s1", "s2"],
        "train",
        "batch retrain",
      );

      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe(
        "http://backend.test/api/v1/workspaces/ws-1/agents/agent-1/knowledge/sources:bulk",
      );
      expect(init.method).toBe("POST");
      expect(JSON.parse(init.body)).toEqual({
        ids: ["s1", "s2"],
        action: "train",
        reason: "batch retrain",
      });
      expect(result).toEqual({ results: [{ id: "s1", status: "queued", job_id: "job-1" }] });
    });
  });
});
