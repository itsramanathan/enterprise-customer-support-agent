"use client";

import { useEffect, useRef, useState, useTransition } from "react";
import { ConfirmDialog } from "@/components/states/ConfirmDialog";
import {
  activeVersionIndicator,
  describeSourceStatus,
  needsTraining,
  sourceErrorText,
} from "@/lib/knowledge-source-display";
import {
  buildUpdateQaSourcePayload,
  buildUpdateTextSourcePayload,
} from "@/lib/knowledge-form";
import { IngestionJob, KnowledgeSource } from "@/lib/types";
import { disableSourceAction, jobStatusAction, trainSourceAction, updateSourceAction } from "./actions";
import { SourceForm, SourceFormSubmitValue } from "./SourceForm";

interface SourceCardProps {
  agentId: string;
  source: KnowledgeSource;
  canMutate: boolean;
}

const TERMINAL_JOB_STATUSES: IngestionJob["status"][] = ["succeeded", "failed"];
const POLL_INTERVAL_MS = 1000;

export function SourceCard({ agentId, source, canMutate }: SourceCardProps) {
  const [isEditing, setIsEditing] = useState(false);
  const [confirmingDisable, setConfirmingDisable] = useState(false);
  const [job, setJob] = useState<IngestionJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    return () => {
      if (pollRef.current) {
        clearInterval(pollRef.current);
      }
    };
  }, []);

  function pollJob(jobId: string) {
    if (pollRef.current) {
      clearInterval(pollRef.current);
    }
    pollRef.current = setInterval(() => {
      jobStatusAction(agentId, jobId)
        .then((latest) => {
          setJob(latest);
          if (TERMINAL_JOB_STATUSES.includes(latest.status) && pollRef.current) {
            clearInterval(pollRef.current);
            pollRef.current = null;
          }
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
        if (!TERMINAL_JOB_STATUSES.includes(newJob.status)) {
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
        <span className="source-card__type">{source.source_type === "text" ? "Text" : "Q&A"}</span>
        <span className="source-card__title" data-testid="source-title">
          {source.title}
        </span>
      </div>

      <p className="source-card__version" data-testid="source-active-version">
        {activeVersionIndicator(source)}
        {needsTraining(source) ? " — version staged, train to activate" : ""}
      </p>

      <p className="source-card__updated">Updated {source.updated_at}</p>

      {errorText ? (
        <p className="source-card__error" data-testid="source-error">
          {errorText}
        </p>
      ) : null}

      {jobStatus ? (
        <p className="source-card__job-status" data-testid="source-job-status">
          Job: {jobStatus}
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
