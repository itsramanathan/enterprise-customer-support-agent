"use client";

import { ReactNode, useEffect, useRef, useState, useTransition } from "react";
import { ConfirmDialog } from "@/components/states/ConfirmDialog";
import {
  activeVersionIndicator,
  describeJobStatus,
  describeSourceStatus,
  describeSourceType,
  isJobTerminal,
  needsTraining,
  shouldRefreshOnJobUpdate,
  sourceErrorText,
} from "@/lib/knowledge-source-display";
import {
  buildUpdateQaSourcePayload,
  buildUpdateTextSourcePayload,
} from "@/lib/knowledge-form";
import { IngestionJob, KnowledgeSource } from "@/lib/types";
import {
  disableSourceAction,
  jobStatusAction,
  refreshSourceAction,
  trainSourceAction,
  updateSourceAction,
} from "./actions";
import { FileActionsSlotContext, FileSourceRow } from "./FileSourceRow";
import { PageFailuresList } from "./PageFailuresList";
import { SourceForm, SourceFormSubmitValue } from "./SourceForm";
import { UrlSyncStatePanel } from "./UrlSyncStatePanel";
import { VersionPreview } from "./VersionPreview";

interface SourceCardProps {
  agentId: string;
  source: KnowledgeSource;
  canMutate: boolean;
  // TASK-0013.3 mount point, threaded through from SourcesBoard — see FileSourceRow.tsx's own
  // doc comment. Default (undefined) renders nothing.
  fileActionsSlot?: (ctx: FileActionsSlotContext) => ReactNode;
}

const POLL_INTERVAL_MS = 1000;

export function SourceCard({ agentId, source, canMutate, fileActionsSlot }: SourceCardProps) {
  const [isEditing, setIsEditing] = useState(false);
  const [confirmingDisable, setConfirmingDisable] = useState(false);
  const [job, setJob] = useState<IngestionJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  // Tracks the job id `refreshSourceAction` has already been fired for, so a terminal status
  // observed repeatedly (e.g. the final poll tick right after the initial train response was
  // already terminal) triggers exactly one refetch — see shouldRefreshOnJobUpdate.
  const refreshedJobIdRef = useRef<string | null>(null);

  useEffect(() => {
    return () => {
      if (pollRef.current) {
        clearInterval(pollRef.current);
      }
    };
  }, []);

  // A derived view that depends on an async job's outcome must be refreshed when the job
  // reaches a terminal state, not when the job is created — this is the single call site both
  // the initial train response and every poll tick route through.
  function refreshIfTerminal(latestJob: IngestionJob) {
    if (shouldRefreshOnJobUpdate(latestJob, refreshedJobIdRef.current)) {
      refreshedJobIdRef.current = latestJob.id;
      void refreshSourceAction(agentId).catch(() => {
        // Best-effort: a failed refresh leaves the card showing the last-known source state;
        // the job status line above still reflects the true terminal outcome.
      });
    }
  }

  function pollJob(jobId: string) {
    if (pollRef.current) {
      clearInterval(pollRef.current);
    }
    pollRef.current = setInterval(() => {
      jobStatusAction(agentId, jobId)
        .then((latest) => {
          setJob(latest);
          if (isJobTerminal(latest.status) && pollRef.current) {
            clearInterval(pollRef.current);
            pollRef.current = null;
          }
          refreshIfTerminal(latest);
        })
        .catch(() => {
          if (pollRef.current) {
            clearInterval(pollRef.current);
            pollRef.current = null;
          }
        });
    }, POLL_INTERVAL_MS);
  }

  function handleTrain() {
    setError(null);
    startTransition(async () => {
      try {
        const newJob = await trainSourceAction(agentId, source.id);
        setJob(newJob);
        if (isJobTerminal(newJob.status)) {
          refreshIfTerminal(newJob);
        } else {
          pollJob(newJob.id);
        }
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "Training failed to start.");
      }
    });
  }

  function handleEditSubmit(value: SourceFormSubmitValue) {
    setError(null);
    startTransition(async () => {
      try {
        const input =
          source.source_type === "text"
            ? buildUpdateTextSourcePayload({ title: value.title, content: value.content })
            : buildUpdateQaSourcePayload({ title: value.title, qa: value.qa });
        await updateSourceAction(agentId, source.id, input);
        setIsEditing(false);
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "Saving the source failed.");
      }
    });
  }

  function handleDisable() {
    setError(null);
    startTransition(async () => {
      try {
        await disableSourceAction(agentId, source.id);
        setConfirmingDisable(false);
      } catch (cause) {
        setConfirmingDisable(false);
        setError(cause instanceof Error ? cause.message : "Disabling the source failed.");
      }
    });
  }

  const { label: statusLabel, tone: statusTone } = describeSourceStatus(source.status);
  const jobStatus = job?.status ?? source.latest_job?.status ?? null;
  const jobStatusDisplay = jobStatus ? describeJobStatus(jobStatus) : null;
  const errorText = job?.status === "failed" ? job.error ?? "Training failed." : sourceErrorText(source);
  const disabled = source.status === "disabled";

  return (
    <li className="source-card" data-testid="source-row">
      <div className="source-card__header">
        <span
          className={`source-card__badge source-card__badge--${statusTone}`}
          data-testid="source-status"
        >
          {statusLabel}
        </span>
        <span className="source-card__type">{describeSourceType(source.source_type)}</span>
        <span className="source-card__title" data-testid="source-title">
          {source.title}
        </span>
      </div>

      <p className="source-card__version" data-testid="source-active-version">
        {activeVersionIndicator(source)}
        {needsTraining(source) ? " — version staged, train to activate" : ""}
      </p>

      <p className="source-card__updated">Updated {source.updated_at}</p>

      {source.file ? (
        <FileSourceRow
          sourceId={source.id}
          file={source.file}
          latestVersion={source.latest_version}
          activeVersion={source.active_version}
          fileActionsSlot={fileActionsSlot}
        />
      ) : null}

      {/* TASK-0016.4-fix (.7's headed run, scope gap): the drawer is generic over source
          type — `preview_source_version` (api/routes/knowledge.py) reads only
          latest_version/active_version, nothing file-specific — but this component only
          ever mounted it inside the `source.file` branch above, so a url source had NO
          §17.2 preview anywhere. Widened, not rebuilt: §17.2: never render latest_version
          under an "Active" heading when active is null (EXP-0010) — the Active disclosure
          only appears once an active version actually exists; a missing pointer is the
          backend's 409, not a UI substitution. Labelling is VersionPreview's own
          (describeVersionRole), unchanged by this widen. text/qa sources are unaffected —
          this drawer has never been mounted for them and this fix doesn't start. */}
      {source.file || source.url ? (
        <div className="version-preview-group" data-testid="version-preview-group">
          {source.latest_version ? (
            <VersionPreview agentId={agentId} sourceId={source.id} which="latest" />
          ) : null}
          {source.active_version ? (
            <VersionPreview agentId={agentId} sourceId={source.id} which="active" />
          ) : null}
        </div>
      ) : null}

      {/* TASK-0016.4 (orchestrator ruling #2): mirrors the `source.file` branch above —
          additive only, no restructuring of this component. `job` here is this card's own
          poll/train state (a full `IngestionJob`, the only shape that carries `progress`);
          `source.latest_job` (`LatestJobSummary`) never does, so a page-failures list from a
          PRIOR session's job is not yet shown — same limitation `PageFailuresList`'s own
          docstring names (backend doesn't emit `progress` on the wire yet either, finding #3,
          routed to .2). */}
      {source.url ? (
        <>
          <UrlSyncStatePanel crawlConfig={source.url.crawl_config} syncState={source.url.sync_state} />
          <PageFailuresList failures={job?.progress?.page_failures} />
        </>
      ) : null}

      {errorText ? (
        <p className="source-card__error" data-testid="source-error">
          {errorText}
        </p>
      ) : null}

      {jobStatusDisplay ? (
        <p
          className={`source-card__job-status source-card__job-status--${jobStatusDisplay.tone}`}
          data-testid="source-job-status"
        >
          Job: {jobStatusDisplay.label}
        </p>
      ) : null}

      {error ? <p className="source-card__action-error">{error}</p> : null}

      {canMutate && !disabled ? (
        <div className="source-card__actions">
          <button
            type="button"
            onClick={handleTrain}
            disabled={isPending}
            data-testid="source-train-button"
          >
            Train
          </button>
          <button
            type="button"
            onClick={() => setIsEditing((value) => !value)}
            disabled={isPending}
            data-testid="source-edit-button"
          >
            {isEditing ? "Cancel edit" : "Edit"}
          </button>
          <button
            type="button"
            onClick={() => setConfirmingDisable(true)}
            disabled={isPending}
            data-testid="source-disable-button"
          >
            Disable
          </button>
        </div>
      ) : null}

      {isEditing ? (
        <SourceForm
          mode="edit"
          initialTitle={source.title}
          initialSourceType={source.source_type}
          // TASK-0016.4 (orchestrator ruling #2): minimal prop pass-through so a url source's
          // edit reaches UrlSourceForm with something to edit. Both stay `undefined` for
          // every text/qa source (source.url is null there).
          sourceId={source.id}
          initialCrawlConfig={source.url?.crawl_config}
          submitLabel="Save new version"
          busy={isPending}
          onSubmit={handleEditSubmit}
          onCancel={() => setIsEditing(false)}
        />
      ) : null}

      {confirmingDisable ? (
        <ConfirmDialog
          title={`Disable "${source.title}"?`}
          description="Its chunks stop being returned by retrieval immediately. This cannot be undone from this screen."
          confirmLabel="Disable"
          onConfirm={handleDisable}
          onCancel={() => setConfirmingDisable(false)}
          busy={isPending}
          testIdPrefix="disable-confirm"
        />
      ) : null}
    </li>
  );
}
