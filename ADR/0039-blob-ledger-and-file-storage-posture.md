# ADR 0039: Blob Ledger & File Storage Posture

- **Status**: Accepted
- **Date**: 2026-08-28
- **Deciders**: Phase 2 remaining-work planning (TASK-0011)
- **Component**: Knowledge Module (file sources), Platform Runtime
- **Relates To**: [ADR 0003](0003-document-ingestion-sync-strategy.md), [ADR 0034](0034-platform-engineering-kubernetes-infrastructure.md), [ADR 0037](0037-pgvector-reference-retrieval-store-and-ingestion-port.md), [ADR 0038](0038-durable-job-execution-and-worker-posture.md), `docs/specs/phase2-contracts.md` §12, `docs/phase2-remaining-plan.md` §3

*Numbering note: the plan's §6 reserved "ADR 0039" for the URL security
kernel's pinned-connection posture; that decision shifts to ADR 0040
(TASK-0014). Files landed first.*

---

## 1. Context & Problem Statement

Slice 1 (ADR 0037) stores knowledge as text the caller pastes into a JSON
body: `source_type` is `text|qa`, the version's `content` column *is* the
content, and every byte the system holds lives in Postgres under the
sanitize-before-persist rule. Files break every one of those assumptions.
Raw bytes must never enter Postgres (they are neither sanitizable nor
searchable as rows, and a 25 MiB PDF in a `text` column is a backup and
replication liability); a filesystem write cannot join a Postgres
transaction, so "the upload is one transaction" — revision 1 of the plan's
claim — is unachievable; a workspace quota checked outside a lock lets two
concurrent uploads both pass; and a download path that reflects a
user-chosen filename or follows a symlink is a content-sniffing or
path-traversal vector. The plan's external review (R2, R7, R10) named all
four, and TASK-0012 (parsing/scanning) and TASK-0013 (the upload UI) cannot
start without a foundation that answers them.

## 2. Decision

1. **The ledger row is the unit of truth for an object; the object is
   derived.** `knowledge_blobs` (contracts §12.1) carries one row per
   object with a closed lifecycle `reserved → written → finalized`, plus
   `reserved|written → deleted` and `finalized → orphaned` that only the
   reconciler performs. Every consumer — download, training, the storage
   summaries — reads the row's `state`, never the filesystem, and accepts
   only `finalized`. This is the same shape as ADR 0038's job row: the
   durable record owns the lifecycle; the external side effect (there, the
   stages; here, the bytes) is reconstructible from it.
2. **Quota is reserved before the object exists, under the lock that
   meters it.** `workspace_storage` is a single row per workspace, locked
   `FOR UPDATE` in the reserve transaction; `used_bytes` rises by the
   declared `Content-Length` before any byte is streamed and is corrected
   to the actual size at finalize. Two uploads serialise on the row and
   cannot both pass. Quota counts **finalized raw bytes of all retained
   versions** (historical included — "stored files" in the UI); extracted
   text, chunks and vectors are Postgres and are not counted.
3. **Bytes are streamed through a port with no whole-object API.**
   `BlobStore` (§12.2) exposes `open_write`, `open_read`, `rename`,
   `delete`, `stat` and nothing that returns `bytes`. The upload routes
   drive a multipart parser from `request.stream()` and refuse mid-stream
   past the declared or configured limit; they never call
   `request.form()` or accept `UploadFile`, both of which spool the whole
   body first. The local adapter stores under opaque UUID-derived keys in
   a `0700` root, opens with `O_NOFOLLOW` and a realpath containment
   check, and finalizes with an atomic rename from a temporary key. An
   S3-compatible adapter is a Phase 7 configuration change behind the same
   port.
4. **Repair is a job, not a hope.** A crash anywhere between reserve and
   finalize leaves a `reserved|written` row. The reconciler (§12.4) is a
   `blob_reconcile` job kind claimed by a worker from **its own queue**
   (compose service `reconciler`, the worker image with
   `KNOWLEDGE_JOB_QUEUE=<reconcile queue>`), enqueued every K seconds by
   the existing scheduler and on demand by a CLI through one enqueue
   function as the seeded system actor, with at most one open row under a
   partial unique index. It deletes temp objects older than T, releases
   their reservation, and marks `finalized` rows whose object is missing
   `orphaned`. It never deletes a finalized object — a future hard-delete
   route is the only deletion path. Every stage is per-row transactional
   and idempotent, so a re-claim after a lost lease converges. Giving the
   reconciler its own queue rather than teaching `claim_next_job` to read
   several queues keeps TASK-0010's proven claim SQL untouched and follows
   the per-consumer partition `0008`'s `queue` column was added for
   (EXP-0012).
5. **The version row is written once, at finalize, with whatever
   processing produced.** Contracts §1's immutability trigger is extended
   to the new file columns; `scan_status`/`scan_engine` are deliberately
   left mutable for TASK-0012's rescan. In this task processing is the
   identity (`content = ''`, `scan_status = 'pending'`), so **train on a
   file source is refused 409 until TASK-0012** — activating an empty
   version would serve a chunkless version (EXP-0010). TASK-0012 must feed
   its parse result *into* finalize, never `UPDATE content` afterwards;
   this seam is the reason finalize takes the processing result as an
   argument. *Superseded in part (2026-08-29, ADR 0041 / contracts §13):
   parsing is a worker train stage per plan rev 2 §4, and `content` is
   filled once from `''` by a trigger-guarded one-shot at a single
   lease-guarded repository site. Finalize keeps its processing-result
   argument with the identity result.*
6. **Sanitize-before-persist is restated for every database row derived
   from content**, with the raw object as the one recorded exception.
   Filenames are normalised (NFC, control characters stripped, length
   capped) and passed through the PII scrubber before storage — a filename
   is content. Refused uploads are audited as `upload_refused` with only
   `{reason_kind, byte_size, mime_declared}`.
7. **Two storage scopes, two roles** (§12.7): agent-scoped finalized
   bytes and version count for `viewer+`; workspace totals with a
   `by_agent` breakdown restricted to readable agents for `admin+`.

## 3. Consequences & Trade-offs

- **Positive**: a crash between the stream and the finalize leaks nothing
  permanently and serves nothing partial; quota is exact and race-free at
  the reference deployment's scale; raw bytes have one home and one port,
  so the S3 move is an adapter; the reconciler inherits ADR 0038's lease,
  heartbeat and idempotency proofs instead of re-deriving them.
- **Positive**: TASK-0012 and TASK-0013 start from a finalized-only
  contract — the parser reads a `finalized` object through `open_read`,
  the UI renders `Source.file.blob_state`.
- **Negative**: `Content-Length` is mandatory (411 without it), so chunked
  uploads are unsupported; the reference UI (TASK-0013) always knows the
  size, and the alternative — reserving `KNOWLEDGE_UPLOAD_MAX_BYTES` for
  every chunked upload — over-reserves quota by the maximum for the
  duration of each upload. Recorded as the seam if a client ever needs it.
- **Negative**: an over-declared `Content-Length` over-reserves until
  finalize corrects it; the reconciler's orphan age bounds how long a
  crashed upload's reservation can hold quota (T, default one hour).
- **Negative**: one more compose service (`reconciler`). Running the
  reconcile queue inside the train worker would save it at the cost of
  multi-queue claim SQL; the partition is the cheaper invariant. A
  Kubernetes Deployment replaces it in Phase 7 (ADR 0034).
- **Negative**: the rename is issued inside the finalize transaction
  immediately before commit, so a crash in that window leaves a `written`
  row whose object sits under the *final* key; the reconciler deletes both
  keys for `written` rows so this is repaired, not leaked — the price of
  a filesystem that cannot join a transaction.
- **Deployment's responsibility (out of the reference scope)**: backups
  and encryption-at-rest of the blob volume, and quota per plan rather
  than the single env value. The port is the seam for both.
- **Deferred**: hard delete (blob and version purge), MIME/magic policy
  and malware scanning (TASK-0012), chunked uploads, per-agent quotas.
