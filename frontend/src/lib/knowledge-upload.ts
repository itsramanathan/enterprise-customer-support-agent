// Pure client-side helpers for the upload control (TASK-0013.3). These are a UX pre-filter
// ONLY — the backend is the authoritative gate (docs/specs/phase2-contracts.md §12.3 step 1:
// "Pre-read refusals" — a missing Content-Length is 411, an oversized one is 413
// `upload_too_large` "before any body byte is read"). Nothing here ever forges the backend's
// decision or lets a caller skip it; a false "ok" here still hits the real check on submit.

// Client-side default mirrors the backend's KNOWLEDGE_UPLOAD_MAX_BYTES default
// (.env.example: 26214400 / 25 MiB, src/enterprise_support_agent/api/config.py). Not read from
// an env var here — API_BASE_URL-style server config is deliberately never exposed to the
// browser (api-client.ts:21-29) and this setting has no `NEXT_PUBLIC_*` counterpart. Callers
// may pass a different `maxBytes`; this constant is only the sensible default for the control.
export const DEFAULT_KNOWLEDGE_UPLOAD_MAX_BYTES = 26_214_400;

export type FileValidationResult = { ok: true } | { ok: false; reason: "empty" | "too_large" };

// Structural typing (not `File`) so this stays test-friendly without jsdom (no browser File
// constructor available in this project's vitest environment — see
// knowledge-source-display.ts's own note on the same constraint) while still matching a real
// browser `File`/`Blob` at every call site.
export interface UploadableFile {
  size: number;
}

export function validateFileForUpload(file: UploadableFile, maxBytes: number): FileValidationResult {
  if (file.size <= 0) {
    return { ok: false, reason: "empty" };
  }
  if (file.size > maxBytes) {
    return { ok: false, reason: "too_large" };
  }
  return { ok: true };
}

// Default `title` for a new file source's POST (§12.3: `title` is POST-only, §1's rules) when
// the uploader does not type one. Strips only the LAST extension (an archive like
// "archive.tar.gz" reads better as "archive.tar" than "archive") and trims surrounding
// whitespace; a name with no extension, or a dotfile whose leading dot is not treated as an
// extension separator, is returned trimmed and non-empty.
// Same-origin relay href for TASK-0013.3's download link (§17.3 / §12.5 / §13.6 — see the
// brief's "download-link trap"): the session cookie is set on the frontend origin, the backend
// is a different origin the browser cannot reliably reach (unresolvable inside compose, and
// cookie-less even where it resolves), so every download link on the page must point at the
// frontend's own `/api/knowledge/download` route handler rather than the backend directly.
// `URLSearchParams` handles percent-encoding, so an id containing `&`/space/etc. round-trips
// safely.
export interface DownloadHrefParams {
  workspaceId: string;
  agentId: string;
  sourceId: string;
  versionId: string;
}

export function buildDownloadHref(params: DownloadHrefParams): string {
  const query = new URLSearchParams({
    ws: params.workspaceId,
    agent: params.agentId,
    source: params.sourceId,
    version: params.versionId,
  });
  return `/api/knowledge/download?${query.toString()}`;
}

// Shared by both relay routes (app/api/knowledge/download, app/api/knowledge/upload). Review
// finding (rejected 0013.3 at fe0c3d5): ws/agent/source/version query params were interpolated
// raw into an upstream URL — a traversal or embedded-URL payload must never reach `fetch`, not
// merely fail once it gets there. Every one of these ids is a `uuid.UUID` path parameter on the
// backend (routes/knowledge.py), so a strict UUID pattern excludes nothing valid.
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isValidUuid(value: string): boolean {
  return UUID_PATTERN.test(value);
}

// Same-origin relay href the UploadControl's browser-side `fetch` posts/puts to (§12.3's
// "refused before any body byte is read" / INV-KNOW-0005: the upload must be a live stream from
// the browser through the frontend's own route handler to the backend, never buffered inside a
// Next server action first — see app/api/knowledge/upload/route.ts's doc comment). `sourceId`
// present selects PUT (new version); absent selects POST (new source, §1's edit rules).
export interface UploadHrefParams {
  workspaceId: string;
  agentId: string;
  sourceId?: string;
}

export function buildUploadHref(params: UploadHrefParams): string {
  const query = new URLSearchParams({ ws: params.workspaceId, agent: params.agentId });
  if (params.sourceId) {
    query.set("source", params.sourceId);
  }
  return `/api/knowledge/upload?${query.toString()}`;
}

export function titleFromFilename(name: string): string {
  const trimmed = name.trim();
  const lastDot = trimmed.lastIndexOf(".");
  // No extension (lastDot === -1), or a dotfile where the only "." is the leading character
  // (lastDot === 0, e.g. ".gitignore") — neither has a real extension to strip.
  if (lastDot <= 0) {
    return trimmed;
  }
  return trimmed.slice(0, lastDot).trim();
}
