"use client";

import { useMemo, useState, useTransition } from "react";
import { hasUnpublishedChanges } from "@/lib/agent-config-diff";
import { AgentConfigVersion } from "@/lib/types";
import { publishDraftAction, saveDraftAction } from "./actions";

interface InstructionsFormProps {
  agentId: string;
  draft: AgentConfigVersion;
  active: AgentConfigVersion | null;
  canPublish: boolean;
}

interface FormState {
  instructions: string;
  modelId: string;
  temperature: number;
  guardrailsText: string;
}

function fromDraft(draft: AgentConfigVersion): FormState {
  return {
    instructions: draft.instructions,
    modelId: draft.model_id,
    temperature: draft.temperature,
    guardrailsText: JSON.stringify(draft.guardrails, null, 2),
  };
}

function toDraftShape(form: FormState): Pick<AgentConfigVersion, "instructions" | "model_id" | "temperature" | "guardrails"> | null {
  try {
    return {
      instructions: form.instructions,
      model_id: form.modelId,
      temperature: form.temperature,
      guardrails: JSON.parse(form.guardrailsText || "{}"),
    };
  } catch {
    return null;
  }
}

/**
 * Build > Instructions editor. The two facts a builder must never confuse:
 *   - "Active published" (top banner) — what production is actually running right now.
 *   - "Draft" (this form) — has no effect until Publish is clicked, however many times it's
 *     saved (docs/specs/phase1-contracts.md §4, §8 QA assertion 2).
 */
export function InstructionsForm({ agentId, draft, active, canPublish }: InstructionsFormProps) {
  const [form, setForm] = useState<FormState>(() => fromDraft(draft));
  const [savedForm, setSavedForm] = useState<FormState>(() => fromDraft(draft));
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();

  const isDirty = useMemo(
    () => JSON.stringify(form) !== JSON.stringify(savedForm),
    [form, savedForm],
  );

  const draftShape = useMemo(() => toDraftShape(savedForm), [savedForm]);
  const unpublished = draftShape
    ? hasUnpublishedChanges({ ...draft, ...draftShape }, active)
    : true;

  function handleSave() {
    setError(null);
    setNotice(null);
    const shape = toDraftShape(form);
    if (!shape) {
      setError("Guardrails must be valid JSON.");
      return;
    }
    startTransition(async () => {
      try {
        await saveDraftAction(agentId, shape);
        setSavedForm(form);
        setNotice("Draft saved. This has not changed what is live.");
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "Saving the draft failed.");
      }
    });
  }

  function handlePublish() {
    setError(null);
    setNotice(null);
    startTransition(async () => {
      try {
        await publishDraftAction(agentId);
        setNotice("Published. This is now live.");
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "Publishing failed.");
      }
    });
  }

  return (
    <div className="instructions-form">
      <div className="instructions-form__status" role="status">
        <span className="instructions-form__badge instructions-form__badge--active">
          Active published: {active ? `v${active.version_number}` : "none yet"}
        </span>
        {isDirty ? (
          <span className="instructions-form__badge instructions-form__badge--dirty">
            Unsaved changes
          </span>
        ) : unpublished ? (
          <span className="instructions-form__badge instructions-form__badge--unpublished">
            Draft has unpublished changes
          </span>
        ) : (
          <span className="instructions-form__badge instructions-form__badge--clean">
            Draft matches live
          </span>
        )}
      </div>

      {error ? <p className="instructions-form__error">{error}</p> : null}
      {notice ? <p className="instructions-form__notice">{notice}</p> : null}

      <label className="instructions-form__field">
        Instructions
        <textarea
          rows={10}
          value={form.instructions}
          onChange={(event) => setForm({ ...form, instructions: event.target.value })}
        />
      </label>

      <label className="instructions-form__field">
        Model
        <input
          value={form.modelId}
          onChange={(event) => setForm({ ...form, modelId: event.target.value })}
        />
      </label>

      <label className="instructions-form__field">
        Temperature
        <input
          type="number"
          min={0}
          max={1}
          step={0.05}
          value={form.temperature}
          onChange={(event) => setForm({ ...form, temperature: Number(event.target.value) })}
        />
      </label>

      <label className="instructions-form__field">
        Guardrails (JSON)
        <textarea
          rows={6}
          value={form.guardrailsText}
          onChange={(event) => setForm({ ...form, guardrailsText: event.target.value })}
        />
      </label>

      <div className="instructions-form__actions">
        <button type="button" onClick={handleSave} disabled={isPending || !isDirty}>
          Save draft
        </button>
        <button
          type="button"
          onClick={handlePublish}
          disabled={isPending || !canPublish || (!unpublished && !isDirty)}
          title={canPublish ? undefined : "Publishing requires the admin or owner role."}
        >
          Publish
        </button>
      </div>
    </div>
  );
}
