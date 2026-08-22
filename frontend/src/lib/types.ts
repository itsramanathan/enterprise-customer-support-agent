// Shared shapes for the Application API boundary.
// Field names mirror `.harness/product_build_memory.md` §5 exactly — do not rename.

export interface ApiErrorEnvelope {
  code: string;
  message: string;
  request_id: string;
  details?: Record<string, unknown>;
}

export class ApiError extends Error {
  code: string;
  requestId: string;
  details?: Record<string, unknown>;
  status: number;

  constructor(envelope: ApiErrorEnvelope, status: number) {
    super(envelope.message);
    this.name = "ApiError";
    this.code = envelope.code;
    this.requestId = envelope.request_id;
    this.details = envelope.details;
    this.status = status;
  }
}

/** Thrown when the API could not be reached at all (no HTTP response, e.g. DNS/connection failure). */
export class ApiUnreachableError extends Error {
  constructor(cause: unknown) {
    super("The Enterprise Customer Support Agent API could not be reached.");
    this.name = "ApiUnreachableError";
    this.cause = cause;
  }
}

export type AgentConfigStatus = "draft" | "published" | "archived";

export interface Agent {
  id: string;
  workspace_id: string;
  name: string;
  status: AgentConfigStatus;
  created_at: string;
  updated_at: string;
}

export interface AgentConfigVersion {
  id: string;
  workspace_id: string;
  agent_id: string;
  version: number;
  status: AgentConfigStatus;
  instructions: string;
  guardrails: string;
  model_config: {
    provider: string;
    model: string;
    temperature: number;
  };
  created_by: string;
  created_at: string;
}
