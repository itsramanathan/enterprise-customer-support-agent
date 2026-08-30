"use client";

import { useParams } from "next/navigation";
import { useState, useTransition } from "react";
import {
  buildCreateUrlSourcePayload,
  buildUpdateCrawlConfigPayload,
  defaultAllowedDomains,
  parseUrlLines,
  validateCrawlForm,
  type CrawlFormValues,
} from "@/lib/knowledge-crawl-form";
import { CrawlConfig } from "@/lib/types";
import { createSourceAction, updateSourceAction } from "./actions";

export interface UrlSourceFormProps {
  mode: "create" | "edit";
  /** Required for `mode="edit"` — the source whose crawl_config is being changed. */
  sourceId?: string;
  initialTitle?: string;
  initialCrawlConfig?: CrawlConfig;
  busy?: boolean;
  onDone: () => void;
  onCancel: () => void;
}

function valuesFromCrawlConfig(cfg?: CrawlConfig): Omit<CrawlFormValues, "seedUrlsText"> & {
  seedUrlsText: string;
} {
  return {
    seedUrlsText: cfg?.seed_urls.join("\n") ?? "",
    sitemapUrlsText: cfg?.sitemap_urls.join("\n") ?? "",
    pathAllowText: cfg?.path_rules.allow.join("\n") ?? "",
    pathDenyText: cfg?.path_rules.deny.join("\n") ?? "",
    maxPages: cfg?.max_pages ?? 50,
    maxDepth: cfg?.max_depth ?? 2,
    scheduleEnabled: cfg?.schedule_enabled ?? false,
    scheduleHours: cfg?.schedule_hours ?? 24,
  };
}

/**
 * Self-contained URL source create/edit form (TASK-0016.4). Deliberately does NOT flow through
 * `SourceForm`'s shared `onSubmit` prop / the boards' create-payload ternaries
 * (`SourcesBoard.tsx`'s `handleCreate`, `SourceCard.tsx`'s `handleEditSubmit`) — both branch
 * `sourceType === "text" ? … : buildXQaPayload(...)`, which would silently misroute a url
 * submission into a Q&A-shaped request. Neither file is in this subtask's owned_paths (both
 * are `.5`'s / TASK-0011's existing components — "reuse, do not edit"), so this component
 * calls `createSourceAction`/`updateSourceAction` (`./actions`, this subtask's single-owner
 * file) directly, and reads `agentId` from the route params rather than a prop threaded down
 * from `SourcesBoard`/`SourceCard` — neither currently passes one to `SourceForm`.
 *
 * `allowed_domains` has no input of its own: it always shows the seed hosts, computed live —
 * "the form shows that default rather than an empty box" (brief §1). There is no
 * `respect_robots` control anywhere in this component; robots is unconditionally respected.
 */
export function UrlSourceForm({
  mode,
  sourceId,
  initialTitle = "",
  initialCrawlConfig,
  busy: busyProp,
  onDone,
  onCancel,
}: UrlSourceFormProps) {
  const params = useParams<{ agentId: string }>();
  const agentId = params.agentId;

  const [title, setTitle] = useState(initialTitle);
  const [values, setValues] = useState<CrawlFormValues>(valuesFromCrawlConfig(initialCrawlConfig));
  const [error, setError] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();
  const busy = busyProp ?? isPending;

  const seedUrls = parseUrlLines(values.seedUrlsText);
  const allowedDomainsPreview = defaultAllowedDomains(seedUrls);

  function update<K extends keyof CrawlFormValues>(key: K, value: CrawlFormValues[K]) {
    setValues((prev) => ({ ...prev, [key]: value }));
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (mode === "create" && !title.trim()) {
      setError("Title is required.");
      return;
    }
    const validationError = validateCrawlForm(values);
    if (validationError) {
      setError(validationError);
      return;
    }
    setError(null);

    startTransition(async () => {
      try {
        if (mode === "create") {
          await createSourceAction(agentId, buildCreateUrlSourcePayload(title, values));
        } else {
          if (!sourceId) {
            throw new Error("Cannot save: no source to edit.");
          }
          await updateSourceAction(agentId, sourceId, buildUpdateCrawlConfigPayload(values));
        }
        onDone();
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "Saving the website source failed.");
      }
    });
  }

  return (
    <form className="url-source-form" data-testid="url-source-form" onSubmit={handleSubmit}>
      {error ? (
        <p className="url-source-form__error" data-testid="url-source-form-error">
          {error}
        </p>
      ) : null}

      {mode === "create" ? (
        <label className="url-source-form__field">
          Title
          <input
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            data-testid="url-source-form-title"
          />
        </label>
      ) : null}

      <label className="url-source-form__field">
        Seed URLs (one per line)
        <textarea
          rows={4}
          value={values.seedUrlsText}
          onChange={(event) => update("seedUrlsText", event.target.value)}
          data-testid="url-source-form-seed-urls"
        />
      </label>

      <label className="url-source-form__field">
        Sitemap URLs (one per line, optional)
        <textarea
          rows={2}
          value={values.sitemapUrlsText}
          onChange={(event) => update("sitemapUrlsText", event.target.value)}
          data-testid="url-source-form-sitemap-urls"
        />
      </label>

      <div className="url-source-form__allowed-domains" data-testid="url-source-form-allowed-domains">
        Allowed domains (from the seed URLs above):{" "}
        {allowedDomainsPreview.length > 0 ? allowedDomainsPreview.join(", ") : "—"}
      </div>

      <label className="url-source-form__field">
        Paths to include (one per line, optional)
        <textarea
          rows={2}
          value={values.pathAllowText}
          onChange={(event) => update("pathAllowText", event.target.value)}
          data-testid="url-source-form-path-allow"
        />
      </label>

      <label className="url-source-form__field">
        Paths to exclude (one per line, optional)
        <textarea
          rows={2}
          value={values.pathDenyText}
          onChange={(event) => update("pathDenyText", event.target.value)}
          data-testid="url-source-form-path-deny"
        />
      </label>

      <p className="url-source-form__hint" data-testid="url-source-form-path-rules-hint">
        If a page matches both an include and an exclude rule, the exclude rule wins.
      </p>

      <label className="url-source-form__field">
        Max pages
        <input
          type="number"
          min={1}
          value={values.maxPages}
          onChange={(event) => update("maxPages", Number(event.target.value))}
          data-testid="url-source-form-max-pages"
        />
      </label>

      <label className="url-source-form__field">
        Max link depth
        <input
          type="number"
          min={0}
          max={5}
          value={values.maxDepth}
          onChange={(event) => update("maxDepth", Number(event.target.value))}
          data-testid="url-source-form-max-depth"
        />
      </label>

      <label className="url-source-form__field">
        <input
          type="checkbox"
          checked={values.scheduleEnabled}
          onChange={(event) => update("scheduleEnabled", event.target.checked)}
          data-testid="url-source-form-schedule-enabled"
        />
        Keep this source in sync automatically
      </label>

      {values.scheduleEnabled ? (
        <fieldset className="url-source-form__schedule-hours" data-testid="url-source-form-schedule-hours">
          <legend>Sync frequency</legend>
          <label>
            <input
              type="radio"
              name="schedule_hours"
              checked={values.scheduleHours === 24}
              onChange={() => update("scheduleHours", 24)}
              data-testid="url-source-form-schedule-hours-24"
            />
            Daily
          </label>
          <label>
            <input
              type="radio"
              name="schedule_hours"
              checked={values.scheduleHours === 168}
              onChange={() => update("scheduleHours", 168)}
              data-testid="url-source-form-schedule-hours-168"
            />
            Weekly
          </label>
        </fieldset>
      ) : null}

      <p className="url-source-form__hint" data-testid="url-source-form-robots-hint">
        robots.txt is always respected — there is no setting to change this.
      </p>

      <div className="url-source-form__actions">
        <button type="submit" disabled={busy} data-testid="url-source-form-submit">
          {mode === "create" ? "Add website source" : "Save"}
        </button>
        <button type="button" onClick={onCancel} disabled={busy} data-testid="url-source-form-cancel">
          Cancel
        </button>
      </div>
    </form>
  );
}
