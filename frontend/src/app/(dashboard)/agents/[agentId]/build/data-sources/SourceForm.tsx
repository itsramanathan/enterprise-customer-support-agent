"use client";

import { useState } from "react";
import { CrawlConfig, QAPair, KnowledgeSourceType } from "@/lib/types";
import {
  validateQaPairs,
  validateTextContent,
  validateTitle,
} from "@/lib/knowledge-form";
import { UrlSourceForm } from "./UrlSourceForm";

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
  // TASK-0016.4 (orchestrator ruling #2): the minimal prop pass-through `mode="edit"` needs to
  // wire a url source's crawl_config edit through to `UrlSourceForm` below. Both stay
  // `undefined` for every text/qa source and for `mode="create"` — `UrlSourceForm` needs
  // neither to create.
  sourceId?: string;
  initialCrawlConfig?: CrawlConfig;
  submitLabel: string;
  busy: boolean;
  onSubmit: (value: SourceFormSubmitValue) => void;
  onCancel: () => void;
}

const EMPTY_PAIR: QAPair = { question: "", answer: "" };

/**
 * Add/edit form for a text, Q&A, or url knowledge source (phase2-plan.md §2 "add/edit text &
 * Q&A"; TASK-0016 §16 adds url). `mode="edit"` fixes the source type (a source's type is
 * immutable once created — §1's domain model has no route to change it) and relabels
 * content/qa fields as "new version" — submitting content/qa here always appends SourceVersion
 * N+1, it never mutates version N (§1 "Edit = new version").
 *
 * The url branch is a MOUNT, not a rewrite of this component's text/qa path: it renders
 * `UrlSourceForm`, which owns its own `<form>`, its own submit/cancel, and calls
 * `createSourceAction`/`updateSourceAction` (`./actions`) directly — it never reaches
 * `handleSubmit` below. This is deliberate (TASK-0016.4 finding #4): `SourcesBoard.tsx`'s
 * `handleCreate` and `SourceCard.tsx`'s `handleEditSubmit` both branch
 * `sourceType === "text" ? … : buildXQaPayload(...)`, which would silently misroute a url
 * submission into a Q&A-shaped request — neither file is this subtask's to edit, so the url
 * path structurally never reaches that ternary at all.
 */
export function SourceForm({
  mode,
  initialTitle = "",
  initialSourceType = "text",
  initialContent = "",
  initialQa,
  sourceId,
  initialCrawlConfig,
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
    // TASK-0016.4 finding #4: a url source never reaches this handler in the first place
    // (UrlSourceForm owns its own <form>/onSubmit), but this guard stays as a STRUCTURAL
    // refusal — not merely "the button isn't rendered" — so a future edit to this component
    // can't silently reopen the path into `onSubmit`'s text/qa-shaped ternary at the caller.
    if (sourceType === "url") {
      return;
    }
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

  // Shared across both the text/qa `<form>` below and the url mount — the operator must be
  // able to switch types before (and, in create mode, after seeing) either subtree, so this
  // renders identically regardless of which branch is chosen. `mode === "edit"` hides it
  // unchanged from before this subtask (a source's type is immutable once created).
  const typeSelector =
    mode === "create" ? (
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
        <label>
          <input
            type="radio"
            name="source_type"
            checked={sourceType === "url"}
            onChange={() => setSourceType("url")}
            data-testid="source-form-type-url"
          />
          Website
        </label>
      </fieldset>
    ) : null;

  // TASK-0016.4 finding #4: a MOUNT, not a rewrite — `UrlSourceForm` owns its own `<form>`,
  // title field (create mode), submit/cancel and network calls. `busy` is deliberately NOT
  // forwarded here: the caller's own pending state (`SourcesBoard`'s/`SourceCard`'s own
  // `startTransition`) never wraps `UrlSourceForm`'s network calls (they bypass those callers'
  // handlers entirely), so forwarding a caller-owned `false` would silently defeat
  // `UrlSourceForm`'s own double-submit guard during its in-flight request.
  if (sourceType === "url") {
    return (
      <div className="source-form" data-testid="source-form">
        {typeSelector}
        <UrlSourceForm
          mode={mode}
          sourceId={sourceId}
          initialTitle={title}
          initialCrawlConfig={initialCrawlConfig}
          onDone={onCancel}
          onCancel={onCancel}
        />
      </div>
    );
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

      {typeSelector}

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
