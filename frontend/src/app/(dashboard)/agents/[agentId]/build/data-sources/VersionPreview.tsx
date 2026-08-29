"use client";

import { useState, useTransition } from "react";
import { describeVersionRole } from "@/lib/knowledge-source-display";
import { ApiError } from "@/lib/types";
import { sourceVersionPreviewAction } from "./actions";

interface VersionPreviewProps {
  agentId: string;
  sourceId: string;
  which: "latest" | "active";
}

type PreviewState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "loaded"; text: string; truncated: boolean; charCount: number }
  | { status: "error"; message: string; requestId?: string };

/**
 * A disclosure that fetches and renders one version's text via `sourceVersionPreviewAction`
 * (§17.1). The heading is `describeVersionRole(which)` rendered **verbatim** — §17.2's rule is
 * "Latest (not yet live)" / "Active (what the agent uses)", never one shown as the other, so
 * this component never composes its own heading text. Nothing here fetches the raw bytes
 * (INV-KNOW-0005) — only the already-extracted, already-capped text the backend returns.
 */
export function VersionPreview({ agentId, sourceId, which }: VersionPreviewProps) {
  const [state, setState] = useState<PreviewState>({ status: "idle" });
  // Review fix (post-0013.2): re-clicking the toggle once a result (success or error) is
  // already loaded used to refire the fetch every time — a disclosure should collapse and
  // re-expand its already-fetched content, not repeat a network call whose answer cannot have
  // changed (the backend route is read-only, §17.1). `expanded` is the visibility state;
  // `state` is the fetch result, fetched at most once per mount.
  const [expanded, setExpanded] = useState(false);
  const [isPending, startTransition] = useTransition();
  const heading = describeVersionRole(which);

  function load() {
    setState({ status: "loading" });
    startTransition(async () => {
      try {
        const preview = await sourceVersionPreviewAction(agentId, sourceId, which);
        setState({
          status: "loaded",
          text: preview.text,
          truncated: preview.truncated,
          charCount: preview.char_count,
        });
      } catch (cause) {
        if (cause instanceof ApiError) {
          setState({ status: "error", message: cause.message, requestId: cause.requestId });
        } else {
          setState({
            status: "error",
            message: cause instanceof Error ? cause.message : "The preview failed to load.",
          });
        }
      }
    });
  }

  function handleToggle() {
    if (state.status === "idle") {
      setExpanded(true);
      load();
      return;
    }
    // Already fetched (loaded or errored) — toggle visibility only, no refetch.
    setExpanded((value) => !value);
  }

  const showBody = expanded && (state.status === "loading" || state.status === "loaded" || state.status === "error");

  return (
    <div className="version-preview" data-testid={`version-preview-${which}`}>
      <button
        type="button"
        className="version-preview__toggle"
        onClick={handleToggle}
        disabled={isPending}
        aria-expanded={expanded}
        data-testid={`version-preview-toggle-${which}`}
      >
        {heading}
      </button>

      {showBody && state.status === "loaded" ? (
        <div className="version-preview__body">
          <h3 className="version-preview__heading">{heading}</h3>
          <pre className="version-preview__text" data-testid={`version-preview-text-${which}`}>
            {state.text || "Not parsed yet."}
          </pre>
          {state.truncated ? (
            <p className="version-preview__truncated" data-testid={`version-preview-truncated-${which}`}>
              showing first {state.text.length} of {state.charCount} characters
            </p>
          ) : null}
        </div>
      ) : null}

      {showBody && state.status === "error" ? (
        <p className="version-preview__error" data-testid={`version-preview-error-${which}`}>
          {state.message}
          {state.requestId ? ` (Reference ID: ${state.requestId})` : ""}
        </p>
      ) : null}
    </div>
  );
}
