"use client";

import { useState, useTransition } from "react";
import { RetrievalChunk } from "@/lib/types";
import { retrievalPreviewAction } from "./actions";

interface RetrievalPreviewPanelProps {
  agentId: string;
}

/**
 * Read-only retrieval preview (docs/specs/phase2-contracts.md §4): query -> active chunks
 * with source provenance, strictly workspace/agent-scoped server-side. Available to every
 * role including viewer (§5) — this component never checks canMutate.
 */
export function RetrievalPreviewPanel({ agentId }: RetrievalPreviewPanelProps) {
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState<number | "">("");
  const [results, setResults] = useState<RetrievalChunk[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    startTransition(async () => {
      try {
        const chunks = await retrievalPreviewAction(
          agentId,
          query,
          limit === "" ? undefined : limit,
        );
        setResults(chunks);
      } catch (cause) {
        setResults(null);
        setError(cause instanceof Error ? cause.message : "Retrieval preview failed.");
      }
    });
  }

  return (
    <section className="retrieval-preview">
      <h2>Retrieval preview</h2>
      <form onSubmit={handleSubmit} className="retrieval-preview__form">
        <label className="retrieval-preview__field">
          Query
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            data-testid="retrieval-preview-query"
          />
        </label>
        <label className="retrieval-preview__field">
          Limit
          <input
            type="number"
            min={1}
            value={limit}
            onChange={(event) =>
              setLimit(event.target.value === "" ? "" : Number(event.target.value))
            }
            data-testid="retrieval-preview-limit"
          />
        </label>
        <button type="submit" disabled={isPending || !query.trim()} data-testid="retrieval-preview-submit">
          Preview
        </button>
      </form>

      {error ? <p className="retrieval-preview__error">{error}</p> : null}

      {results ? (
        <ul className="retrieval-preview__results" data-testid="retrieval-preview-results">
          {results.length === 0 ? (
            <li className="retrieval-preview__empty">No chunks matched this query.</li>
          ) : (
            results.map((chunk) => (
              <li
                key={chunk.chunk_id}
                className="retrieval-preview__result"
                data-testid="retrieval-preview-result"
              >
                <p className="retrieval-preview__result-text">{chunk.text}</p>
                <p className="retrieval-preview__result-meta">
                  {chunk.source.title ?? "Unknown source"} · v{chunk.source.version ?? "?"} · score{" "}
                  {chunk.score.toFixed(3)}
                </p>
              </li>
            ))
          )}
        </ul>
      ) : null}
    </section>
  );
}
