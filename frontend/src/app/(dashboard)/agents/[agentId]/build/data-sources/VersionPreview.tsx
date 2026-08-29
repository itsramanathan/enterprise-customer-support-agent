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

  return (
    <div className="version-preview" data-testid={`version-preview-${which}`}>
      <button
        type="button"
        className="version-preview__toggle"
        onClick={load}
        disabled={isPending}
        data-testid={`version-preview-toggle-${which}`}
      >
        {heading}
      </button>

      {state.status === "loaded" ? (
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

      {state.status === "error" ? (
        <p className="version-preview__error" data-testid={`version-preview-error-${which}`}>
          {state.message}
          {state.requestId ? ` (Reference ID: ${state.requestId})` : ""}
        </p>
      ) : null}
    </div>
  );
}
