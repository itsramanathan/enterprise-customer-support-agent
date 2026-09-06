import { CreateSourceInput, UpdateSourceInput } from "./api-client";
import { QAPair } from "./types";

/**
 * Client-side validation mirroring the 422 rules in docs/specs/phase2-contracts.md §1 and
 * src/enterprise_support_agent/api/routes/knowledge.py exactly (title 1..200 chars, qa
 * 1..500 pairs each field 1..4000 chars). The SERVER remains the authority — every rule here
 * has a matching backend check that actually enforces it; this module only fails fast so a
 * builder doesn't wait on a round trip for a mistake the client can already see.
 */
export const KNOWLEDGE_TITLE_MAX_CHARS = 200;
export const KNOWLEDGE_QA_MAX_PAIRS = 500;
export const KNOWLEDGE_QA_FIELD_MAX_CHARS = 4000;
export const KNOWLEDGE_DEFAULT_MAX_CONTENT_CHARS = 200_000;

export function validateTitle(title: string): string | null {
  const trimmed = title.trim();
  if (!trimmed) {
    return "Title is required.";
  }
  if (trimmed.length > KNOWLEDGE_TITLE_MAX_CHARS) {
    return `Title must be at most ${KNOWLEDGE_TITLE_MAX_CHARS} characters.`;
  }
  return null;
}

export function validateTextContent(
  content: string,
  maxChars: number = KNOWLEDGE_DEFAULT_MAX_CONTENT_CHARS,
): string | null {
  const trimmed = content.trim();
  if (!trimmed) {
    return "Content is required.";
  }
  if (trimmed.length > maxChars) {
    return `Content must be at most ${maxChars} characters.`;
  }
  return null;
}

export function validateQaPairs(pairs: QAPair[]): string | null {
  if (pairs.length === 0) {
    return "At least one Q&A pair is required.";
  }
  if (pairs.length > KNOWLEDGE_QA_MAX_PAIRS) {
    return `At most ${KNOWLEDGE_QA_MAX_PAIRS} Q&A pairs are allowed.`;
  }
  for (const [index, pair] of pairs.entries()) {
    if (!pair.question.trim()) {
      return `Question ${index + 1} must not be blank.`;
    }
    if (!pair.answer.trim()) {
      return `Answer ${index + 1} must not be blank.`;
    }
    if (pair.question.trim().length > KNOWLEDGE_QA_FIELD_MAX_CHARS) {
      return `Question ${index + 1} must be at most ${KNOWLEDGE_QA_FIELD_MAX_CHARS} characters.`;
    }
    if (pair.answer.trim().length > KNOWLEDGE_QA_FIELD_MAX_CHARS) {
      return `Answer ${index + 1} must be at most ${KNOWLEDGE_QA_FIELD_MAX_CHARS} characters.`;
    }
  }
  return null;
}

export function buildCreateTextSourcePayload(
  title: string,
  content: string,
  reason?: string,
): CreateSourceInput {
  return {
    source_type: "text",
    title: title.trim(),
    content,
    ...(reason ? { reason } : {}),
  };
}

export function buildCreateQaSourcePayload(
  title: string,
  qa: QAPair[],
  reason?: string,
): CreateSourceInput {
  return {
    source_type: "qa",
    title: title.trim(),
    qa,
    ...(reason ? { reason } : {}),
  };
}

export function buildUpdateTextSourcePayload(
  fields: { title?: string; content?: string },
  reason?: string,
): UpdateSourceInput {
  return {
    ...(fields.title !== undefined ? { title: fields.title.trim() } : {}),
    ...(fields.content !== undefined ? { content: fields.content } : {}),
    ...(reason ? { reason } : {}),
  };
}

export function buildUpdateQaSourcePayload(
  fields: { title?: string; qa?: QAPair[] },
  reason?: string,
): UpdateSourceInput {
  return {
    ...(fields.title !== undefined ? { title: fields.title.trim() } : {}),
    ...(fields.qa !== undefined ? { qa: fields.qa } : {}),
    ...(reason ? { reason } : {}),
  };
}
