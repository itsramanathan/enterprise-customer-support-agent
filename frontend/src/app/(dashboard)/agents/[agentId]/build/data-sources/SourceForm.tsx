"use client";

import { useState } from "react";
import { QAPair, KnowledgeSourceType } from "@/lib/types";
import {
  validateQaPairs,
  validateTextContent,
  validateTitle,
} from "@/lib/knowledge-form";

export interface SourceFormSubmitValue {
  title: string;
  sourceType: KnowledgeSourceType;
  content: string;
  qa: QAPair[];
}

interface SourceFormProps {
  mode: "create" | "edit";
  initialTitle?: string;
  initialSourceType?: KnowledgeSourceType;
  initialContent?: string;
  initialQa?: QAPair[];
  submitLabel: string;
  busy: boolean;
  onSubmit: (value: SourceFormSubmitValue) => void;
  onCancel: () => void;
}

const EMPTY_PAIR: QAPair = { question: "", answer: "" };

/**
 * Add/edit form for a text or Q&A knowledge source (phase2-plan.md §2 "add/edit text & Q&A").
 * `mode="edit"` fixes the source type (a source's type is immutable once created — §1's
 * domain model has no route to change it) and relabels content/qa fields as "new version" —
 * submitting content/qa here always appends SourceVersion N+1, it never mutates version N
 * (§1 "Edit = new version").
 */
export function SourceForm({
  mode,
  initialTitle = "",
  initialSourceType = "text",
  initialContent = "",
  initialQa,
  submitLabel,
  busy,
  onSubmit,
  onCancel,
}: SourceFormProps) {
  const [title, setTitle] = useState(initialTitle);
  const [sourceType, setSourceType] = useState<KnowledgeSourceType>(initialSourceType);
  const [content, setContent] = useState(initialContent);
  const [qa, setQa] = useState<QAPair[]>(initialQa && initialQa.length > 0 ? initialQa : [{ ...EMPTY_PAIR }]);
  const [error, setError] = useState<string | null>(null);

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    const titleError = validateTitle(title);
    if (titleError) {
      setError(titleError);
      return;
    }
    if (sourceType === "text") {
      const contentError = validateTextContent(content);
      if (contentError) {
        setError(contentError);
        return;
      }
    } else {
      const qaError = validateQaPairs(qa);
      if (qaError) {
        setError(qaError);
        return;
      }
    }
    setError(null);
    onSubmit({ title, sourceType, content, qa });
  }

  function updatePair(index: number, field: "question" | "answer", value: string) {
    setQa((pairs) => pairs.map((pair, i) => (i === index ? { ...pair, [field]: value } : pair)));
  }

  function addPair() {
    setQa((pairs) => [...pairs, { ...EMPTY_PAIR }]);
  }

  function removePair(index: number) {
    setQa((pairs) => (pairs.length > 1 ? pairs.filter((_, i) => i !== index) : pairs));
  }

  return (
    <form className="source-form" data-testid="source-form" onSubmit={handleSubmit}>
      {error ? (
        <p className="source-form__error" data-testid="source-form-error">
          {error}
        </p>
      ) : null}

      <label className="source-form__field">
        Title
        <input
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          data-testid="source-form-title"
        />
      </label>

      {mode === "create" ? (
        <fieldset className="source-form__type" data-testid="source-form-type">
          <legend>Type</legend>
          <label>
            <input
              type="radio"
              name="source_type"
              checked={sourceType === "text"}
              onChange={() => setSourceType("text")}
              data-testid="source-form-type-text"
            />
            Text
          </label>
          <label>
            <input
              type="radio"
              name="source_type"
              checked={sourceType === "qa"}
              onChange={() => setSourceType("qa")}
              data-testid="source-form-type-qa"
            />
            Q&amp;A
          </label>
        </fieldset>
      ) : null}

      {sourceType === "text" ? (
        <label className="source-form__field">
          {mode === "edit" ? "New content (creates a new version)" : "Content"}
          <textarea
            rows={8}
            value={content}
            onChange={(event) => setContent(event.target.value)}
            data-testid="source-form-content"
          />
        </label>
      ) : (
        <div className="source-form__qa" data-testid="source-form-qa">
          <p>{mode === "edit" ? "New Q&A pairs (creates a new version)" : "Q&A pairs"}</p>
          {qa.map((pair, index) => (
            <div className="source-form__qa-pair" data-testid="source-form-qa-pair" key={index}>
              <label>
                Question
                <input
                  value={pair.question}
                  onChange={(event) => updatePair(index, "question", event.target.value)}
                  data-testid="source-form-qa-question"
                />
              </label>
              <label>
                Answer
                <input
                  value={pair.answer}
                  onChange={(event) => updatePair(index, "answer", event.target.value)}
                  data-testid="source-form-qa-answer"
                />
              </label>
              <button
                type="button"
                onClick={() => removePair(index)}
                disabled={qa.length <= 1}
                data-testid="source-form-qa-remove-pair"
              >
                Remove pair
              </button>
            </div>
          ))}
          <button type="button" onClick={addPair} data-testid="source-form-qa-add-pair">
            Add pair
          </button>
        </div>
      )}

      <div className="source-form__actions">
        <button type="submit" disabled={busy} data-testid="source-form-submit">
          {submitLabel}
        </button>
        <button type="button" onClick={onCancel} disabled={busy} data-testid="source-form-cancel">
          Cancel
        </button>
      </div>
    </form>
  );
}
