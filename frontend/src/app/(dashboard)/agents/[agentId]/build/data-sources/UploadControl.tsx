"use client";

import { useRouter } from "next/navigation";
import { useId, useRef, useState, useTransition } from "react";
import {
  buildDownloadHref,
  buildUploadHref,
  DEFAULT_KNOWLEDGE_UPLOAD_MAX_BYTES,
  titleFromFilename,
  validateFileForUpload,
} from "@/lib/knowledge-upload";
import { ApiError, ApiErrorEnvelope, KnowledgeSource } from "@/lib/types";
import { FileActionsSlotContext } from "./FileSourceRow";

interface UploadControlProps {
  workspaceId: string;
  agentId: string;
  // When set, PUTs a new version onto this existing file source instead of POSTing a new one
  // (§12.3, §1 "edit = new version"). No caller passes this yet — the only mount point wired so
  // far is `UploadSlot` at the top of the board, which only ever creates a new source (see
  // TASK-0013.3's report: SourceCard/FileSourceRow have no per-source slot for a "new version"
  // affordance, and both are owned by .2). Kept as a prop so this same component covers the PUT
  // case the moment such a slot exists, without a second component to keep in sync.
  sourceId?: string;
  maxBytes?: number;
  onUploaded?: (source: KnowledgeSource) => void;
}

function isErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  return (
    typeof value === "object" &&
    value !== null &&
    "code" in value &&
    "message" in value &&
    "request_id" in value
  );
}

function formatMaxBytes(bytes: number): string {
  const mb = bytes / (1024 * 1024);
  const rounded = Math.round(mb * 10) / 10;
  return `${rounded} MB`;
}

/**
 * Drag/drop + file-input control for uploading a knowledge file source (TASK-0013.3;
 * docs/phase2-remaining-plan.md §5 "Upload control (drag/drop + input, keyboard operable)").
 *
 * Keyboard operability: the visible drop zone is a `<label htmlFor>` bound to a real
 * `<input type="file">` that is only visually hidden (`.upload-control__input`, never
 * `display:none`/`hidden`), so it stays in the Tab order and keeps every native file-input
 * keyboard behavior — Enter/Space opens the OS picker with no custom key handler here. Drag
 * events (`onDragOver`/`onDragLeave`/`onDrop`, each `preventDefault()`) only toggle the
 * `.upload-control--dragover` visual and are a pure enhancement: a dropped file and a
 * picker-selected file both flow through the same `stageFile` path, so the keyboard-only
 * journey (Tab, Enter/Space, pick a file, Tab to Upload, Enter) works identically with drag
 * support entirely absent.
 *
 * Selecting a file only STAGES it (shows the name, and — for a new source — an editable title
 * defaulted via `titleFromFilename`); the actual mutating POST/PUT fires only on submit
 * (`upload-submit`), never on selection, so a keyboard/drag interaction can never trigger a
 * network write as a side effect of merely picking or dropping a file.
 */
export function UploadControl({
  workspaceId,
  agentId,
  sourceId,
  maxBytes = DEFAULT_KNOWLEDGE_UPLOAD_MAX_BYTES,
  onUploaded,
}: UploadControlProps) {
  const router = useRouter();
  const inputId = useId();
  const hintId = `${inputId}-hint`;
  const inputRef = useRef<HTMLInputElement>(null);
  const [isDragOver, setIsDragOver] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const [isPending, startTransition] = useTransition();

  function stageFile(candidate: File, extraNotice?: string) {
    setError(null);
    const validation = validateFileForUpload(candidate, maxBytes);
    if (!validation.ok) {
      // This is a UX pre-filter only (knowledge-upload.ts's own docstring) — the backend's
      // pre-read Content-Length check (§12.3 step 1) is the real, authoritative gate; a false
      // "ok" here still hits it on submit.
      const message =
        validation.reason === "empty"
          ? "That file is empty — choose a file with content."
          : `That file is larger than the ${formatMaxBytes(maxBytes)} limit.`;
      setError(message);
      setStatus(message);
      setFile(null);
      if (inputRef.current) inputRef.current.value = "";
      return;
    }
    setFile(candidate);
    if (!sourceId) {
      setTitle(titleFromFilename(candidate.name));
    }
    setStatus(`Selected "${candidate.name}". Ready to upload.${extraNotice ? ` ${extraNotice}` : ""}`);
  }

  function handleChange(event: React.ChangeEvent<HTMLInputElement>) {
    const candidate = event.target.files?.[0];
    if (candidate) stageFile(candidate);
  }

  function handleDrop(event: React.DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    setIsDragOver(false);
    const dropped = event.dataTransfer.files;
    const candidate = dropped?.[0];
    if (!candidate) return;
    // Only ever upload one file at a time (§12.3's `file` part is singular) — a multi-file
    // drop silently used only the first, which reads as a bug to anyone who dropped a batch.
    // Say so explicitly rather than staying silent about the rest.
    stageFile(candidate, dropped.length > 1 ? "Only the first file is used." : undefined);
  }

  function reset() {
    setFile(null);
    setTitle("");
    if (inputRef.current) inputRef.current.value = "";
  }

  function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!file || isPending) return;
    setError(null);

    // §12.3/§12.6 + the brief's "Known traps": pass the browser-supplied File straight into a
    // FormData and hand that whole FormData to `fetch` as the body so the runtime computes a
    // real Content-Length — the known 411 `length_required` trap comes from reassembling the
    // body any other way. Never set a Content-Type here either — `fetch` sets its own
    // boundary-carrying one for a FormData body, and setting one manually destroys it
    // (`multipart_invalid`).
    //
    // Review finding (rejected 0013.3 at fe0c3d5): this used to call a Next SERVER action
    // (uploadSourceAction/uploadSourceVersionAction), which reads the whole multipart body into
    // memory inside the Next process before the backend ever sees a byte — the opposite of
    // §12.3's "refused before any body byte is read" / INV-KNOW-0005. Posting straight to
    // app/api/knowledge/upload/route.ts from the BROWSER means the bytes stream browser ->
    // Next's edge (no server-action serialization boundary) -> backend.
    const formData = new FormData();
    formData.append("file", file);
    if (!sourceId) {
      formData.append("title", title.trim() || titleFromFilename(file.name));
    }

    const uploadedFileName = file.name;
    const href = buildUploadHref({ workspaceId, agentId, sourceId });

    startTransition(async () => {
      let response: Response;
      try {
        response = await fetch(href, { method: sourceId ? "PUT" : "POST", body: formData });
      } catch {
        const message = "Uploading the file failed — the server could not be reached.";
        setError(message);
        setStatus(message);
        return;
      }

      const body = await response.json().catch(() => null);

      if (!response.ok) {
        // Same policy as SourceCard.tsx's handleTrain: the backend's translated message (with
        // its support code, §2.1) reaches the screen unchanged, never re-authored here.
        const message = isErrorEnvelope(body)
          ? new ApiError(body, response.status).message
          : `Uploading the file failed with status ${response.status}.`;
        setError(message);
        setStatus(message);
        return;
      }

      setStatus(`Uploaded "${uploadedFileName}".`);
      reset();
      onUploaded?.((body as { source: KnowledgeSource }).source);
      // The relay bypasses every Next server action, so nothing already called
      // `revalidatePath` for this mutation (actions.ts's uploadSourceAction normally would) —
      // this is what makes the freshly uploaded source/version show up in the list.
      router.refresh();
    });
  }

  return (
    <form onSubmit={handleSubmit} data-testid="upload-form">
      <label
        htmlFor={inputId}
        className={`upload-control${isDragOver ? " upload-control--dragover" : ""}`}
        aria-describedby={hintId}
        aria-busy={isPending}
        onDragOver={(event) => {
          event.preventDefault();
          setIsDragOver(true);
        }}
        onDragLeave={(event) => {
          event.preventDefault();
          setIsDragOver(false);
        }}
        onDrop={handleDrop}
        data-testid="upload-dropzone"
      >
        {file
          ? file.name
          : sourceId
            ? "Drop a file here, or choose one to add a new version"
            : "Drop a file here, or choose one to upload"}
        <input
          ref={inputRef}
          id={inputId}
          type="file"
          className="upload-control__input"
          onChange={handleChange}
          disabled={isPending}
          data-testid="upload-input"
        />
      </label>
      {/* No dedicated CSS class for this hint — .2's globals.css lands only .upload-control*
          for the dropzone/error/input (TASK-0013.3 does not touch that file, EXP-0004), so
          this stays unstyled/inherits rather than inventing an unbacked classname. */}
      <p id={hintId}>Up to {formatMaxBytes(maxBytes)}.</p>

      {file && !sourceId ? (
        <label>
          Title
          <input
            type="text"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            disabled={isPending}
            data-testid="upload-title"
          />
        </label>
      ) : null}

      {file ? (
        <button type="submit" disabled={isPending} data-testid="upload-submit">
          {isPending ? "Uploading…" : "Upload"}
        </button>
      ) : null}

      {error ? (
        <p className="upload-control__error" data-testid="upload-error">
          {error}
        </p>
      ) : null}

      {/* Live region: announces staging/success/failure to assistive tech without moving focus,
          per the brief's "a role=status live region announces success/failure". */}
      <p role="status" data-testid="upload-status">
        {status}
      </p>
    </form>
  );
}

interface VersionDownloadLinkProps {
  ctx: FileActionsSlotContext;
  workspaceId: string;
  agentId: string;
  canMutate: boolean;
}

/**
 * Editor-only download link for one file version, mounted via `SourcesBoard`'s
 * `fileActionsSlot` render prop (FileSourceRow.tsx's `FileActionsSlotContext` — TASK-0013.2
 * landed the slot after TASK-0013.3 reported no per-version mount point existed). Points at the
 * same-origin `/api/knowledge/download` relay (this task's own route.ts) rather than the
 * backend directly — see that route's doc comment for the download-link trap.
 *
 * §12.5: download is editor+, so this renders nothing for a viewer even though the backend
 * would also enforce it (INV-AUTHZ-0001 — this is cosmetic, not the real gate). §13.6: a
 * `flagged` version renders a disabled explanation instead of a link that would 409 — the
 * relay's 409 handling stays correct regardless (a rescan can flag a version between render and
 * click, the brief's "recorded accepted race"). Only a `finalized` blob is ever linked (§12.5);
 * any other blob_state renders nothing rather than a link that cannot succeed yet.
 */
export function VersionDownloadLink({ ctx, workspaceId, agentId, canMutate }: VersionDownloadLinkProps) {
  if (!canMutate) {
    return null;
  }
  if (ctx.file.scan_status === "flagged") {
    return (
      <span data-testid="version-download-disabled">
        Download unavailable — this file was flagged by malware scanning.
      </span>
    );
  }
  if (ctx.file.blob_state !== "finalized") {
    return null;
  }
  const href = buildDownloadHref({
    workspaceId,
    agentId,
    sourceId: ctx.sourceId,
    versionId: ctx.versionId,
  });
  return (
    <a href={href} data-testid="version-download-link">
      Download
    </a>
  );
}
