import { describe, expect, it } from "vitest";
import {
  buildCreateQaSourcePayload,
  buildCreateTextSourcePayload,
  buildUpdateQaSourcePayload,
  buildUpdateTextSourcePayload,
  KNOWLEDGE_QA_FIELD_MAX_CHARS,
  KNOWLEDGE_QA_MAX_PAIRS,
  KNOWLEDGE_TITLE_MAX_CHARS,
  validateQaPairs,
  validateTextContent,
  validateTitle,
} from "./knowledge-form";

// Mirrors the server-side 422 rules in docs/specs/phase2-contracts.md §1 and
// src/enterprise_support_agent/api/routes/knowledge.py so the UI fails fast — the server
// remains the authority; this is a fail-fast convenience, never a substitute for the 422.

describe("validateTitle", () => {
  it("rejects a blank title", () => {
    expect(validateTitle("")).not.toBeNull();
    expect(validateTitle("   ")).not.toBeNull();
  });

  it("accepts a normal title", () => {
    expect(validateTitle("Refund policy")).toBeNull();
  });

  it(`rejects a title over ${KNOWLEDGE_TITLE_MAX_CHARS} characters`, () => {
    expect(validateTitle("a".repeat(KNOWLEDGE_TITLE_MAX_CHARS + 1))).not.toBeNull();
  });

  it(`accepts a title of exactly ${KNOWLEDGE_TITLE_MAX_CHARS} characters`, () => {
    expect(validateTitle("a".repeat(KNOWLEDGE_TITLE_MAX_CHARS))).toBeNull();
  });
});

describe("validateTextContent", () => {
  it("rejects blank content", () => {
    expect(validateTextContent("")).not.toBeNull();
    expect(validateTextContent("   \n  ")).not.toBeNull();
  });

  it("accepts normal content", () => {
    expect(validateTextContent("Refunds within 30 days.")).toBeNull();
  });

  it("rejects content over the given max chars", () => {
    expect(validateTextContent("a".repeat(11), 10)).not.toBeNull();
  });

  it("accepts content at exactly the given max chars", () => {
    expect(validateTextContent("a".repeat(10), 10)).toBeNull();
  });
});

describe("validateQaPairs", () => {
  it("rejects zero pairs", () => {
    expect(validateQaPairs([])).not.toBeNull();
  });

  it(`rejects more than ${KNOWLEDGE_QA_MAX_PAIRS} pairs`, () => {
    const pairs = Array.from({ length: KNOWLEDGE_QA_MAX_PAIRS + 1 }, (_, i) => ({
      question: `Q${i}`,
      answer: `A${i}`,
    }));
    expect(validateQaPairs(pairs)).not.toBeNull();
  });

  it(`accepts exactly ${KNOWLEDGE_QA_MAX_PAIRS} pairs`, () => {
    const pairs = Array.from({ length: KNOWLEDGE_QA_MAX_PAIRS }, (_, i) => ({
      question: `Q${i}`,
      answer: `A${i}`,
    }));
    expect(validateQaPairs(pairs)).toBeNull();
  });

  it("rejects a pair with a blank question or answer", () => {
    expect(validateQaPairs([{ question: "", answer: "A" }])).not.toBeNull();
    expect(validateQaPairs([{ question: "Q", answer: "  " }])).not.toBeNull();
  });

  it(`rejects a field over ${KNOWLEDGE_QA_FIELD_MAX_CHARS} characters`, () => {
    expect(
      validateQaPairs([{ question: "a".repeat(KNOWLEDGE_QA_FIELD_MAX_CHARS + 1), answer: "A" }]),
    ).not.toBeNull();
  });

  it("accepts a well-formed pair list", () => {
    expect(validateQaPairs([{ question: "Refunds?", answer: "Within 30 days." }])).toBeNull();
  });
});

describe("buildCreateTextSourcePayload", () => {
  it("builds a text source_type payload with trimmed title", () => {
    expect(buildCreateTextSourcePayload("  Refund policy  ", "Refunds within 30 days.")).toEqual({
      source_type: "text",
      title: "Refund policy",
      content: "Refunds within 30 days.",
    });
  });

  it("includes reason only when provided", () => {
    expect(buildCreateTextSourcePayload("Title", "Content", "seeding docs")).toEqual({
      source_type: "text",
      title: "Title",
      content: "Content",
      reason: "seeding docs",
    });
  });
});

describe("buildCreateQaSourcePayload", () => {
  it("builds a qa source_type payload", () => {
    expect(
      buildCreateQaSourcePayload("FAQ", [{ question: "Refunds?", answer: "Within 30 days." }]),
    ).toEqual({
      source_type: "qa",
      title: "FAQ",
      qa: [{ question: "Refunds?", answer: "Within 30 days." }],
    });
  });
});

describe("buildUpdateTextSourcePayload", () => {
  it("omits fields that were not changed", () => {
    expect(buildUpdateTextSourcePayload({ title: "New title" })).toEqual({ title: "New title" });
    expect(buildUpdateTextSourcePayload({ content: "New content" })).toEqual({
      content: "New content",
    });
  });

  it("includes both title and content when both changed", () => {
    expect(buildUpdateTextSourcePayload({ title: "New title", content: "New content" })).toEqual({
      title: "New title",
      content: "New content",
    });
  });
});

describe("buildUpdateQaSourcePayload", () => {
  it("omits qa when only the title changed", () => {
    expect(buildUpdateQaSourcePayload({ title: "New title" })).toEqual({ title: "New title" });
  });

  it("includes qa when the pairs changed", () => {
    expect(
      buildUpdateQaSourcePayload({ qa: [{ question: "Q", answer: "A" }] }),
    ).toEqual({ qa: [{ question: "Q", answer: "A" }] });
  });
});
