# ADR 0041: Isolated Parser & File Processing Posture

- **Status**: Accepted
- **Date**: 2026-08-29
- **Deciders**: Phase 2 remaining-work planning (TASK-0012)
- **Component**: Knowledge Module (file sources), Platform Runtime
- **Relates To**: [ADR 0003](0003-document-ingestion-sync-strategy.md), [ADR 0037](0037-pgvector-reference-retrieval-store-and-ingestion-port.md), [ADR 0038](0038-durable-job-execution-and-worker-posture.md), [ADR 0039](0039-blob-ledger-and-file-storage-posture.md), `docs/specs/phase2-contracts.md` §13, `docs/phase2-remaining-plan.md` §4, §8.3, §10 R3/R10

*Numbering note: the plan's §6 reserves ADR 0040 for the URL security
kernel (TASK-0014, pinned-connection posture — the number ADR 0039's own
note shifted it to). This decision therefore takes 0041; 0040 stays
reserved and is not skipped by mistake.*

*Supersession note: this ADR supersedes ONE sentence of ADR 0039 §2.5 —
"TASK-0012 must feed its parse result *into* finalize, never `UPDATE
content` afterwards; this seam is the reason finalize takes the processing
result as an argument." That sentence assumed processing happens in the
upload request. `docs/phase2-remaining-plan.md` rev 2 §4 withdrew that
assumption ("parsing is a train stage, and the version row stores the
extracted text once the stage succeeds") after ADR 0039 was written. §2.1
below records what replaces it. Every other clause of ADR 0039 stands, and
finalize keeps its processing-result argument (the identity result,
`content = ''`, `scan_status = 'pending'`).*

---

## 1. Context & Problem Statement

TASK-0011 gave an uploaded file exactly one home (the blob store behind a
streaming port) and a version row whose `content` is `''`, and refused
`train` on a file source (409) because activating an empty version would
serve a chunkless version (EXP-0010). Nothing can yet turn stored bytes
into retrievable text — and the one place that could do it naively, the
API request, is exactly where a hostile file must never be opened. A
decompression bomb, a ten-thousand-page PDF, an XML with recursive entity
expansion, or a polyglot whose declared MIME lies can exhaust the request
worker; a parser CVE executes inside the process that holds every
tenant's session-signing key and database credentials. The plan's
external review (R3, R10) asked for parsing in a resource-limited child
with decompression/page/character/time caps, a MIME/magic/encryption/
polyglot policy, a malware-scan port with scan metadata on the version row
and a rescan path, and a poisoned-content boundary proven structurally
rather than by a three-word grep (§8.3).

Two constraints already in the codebase shape the answer. The version
row's immutability trigger (migration 0006, extended by 0009) freezes
`content`; and ADR 0039 §2.5 assumed the parse result would be fed into
finalize — an assumption the plan withdrew. This decision must say how
text reaches an existing row exactly once without reopening the row to
arbitrary rewrites, and must keep INV-KNOW-0005's raw-bytes boundary true
with a second reader.

## 2. Decision

1. **Parsing is a train stage on the worker, and the version row's
   `content` is written exactly once by a trigger-guarded one-shot.** The
   train job for a `source_type = 'file'` source runs `scan → parse →
   sanitize → chunk → embed → stage → activate` inside the ONE stage
   implementation (`ingestion_pipeline.run_claimed_job`, INV-KNOW-0002).
   Migration `0010` replaces the guard trigger so `content` and
   `content_sha256` may change together **once** — from `content = ''` to
   non-empty, only while `blob_id IS NOT NULL` and `status = 'staged'` —
   and rejects every other change exactly as before. One repository
   method, `record_parse_result`, performs that write as a lease-guarded
   compare-and-set (`WHERE content = '' AND status = 'staged'`, plus the
   job's `lease_owner … AND status = 'running'` guard, INV-KNOW-0003) and
   returns `bool`; a static invariant pins it as the only `UPDATE` site of
   `knowledge_source_versions.content` under `src/`, so the trigger's
   allowance cannot be burnt by another path. *Why not a new version row
   per parse:* a train job names one `source_version_id` (0008's CHECK),
   `Source.file` reads the latest version, and a re-claim after a lost
   lease must converge on the same row — with the CAS, the second claimant
   finds `content <> ''`, skips parse, and stages the identical chunk set.
   *Why not parse in the upload request:* plan §4; §1 above.
2. **The parser is a separate address space with explicit ceilings whose
   only output is a typed value.** `adapters/knowledge/parser_sandbox.py::
   parse_in_child(data, mime_type, *, timeout_s, memory_mb, max_chars,
   max_pages, max_decompressed_bytes) -> str | ParseError` spawns one child
   per parse (`multiprocessing` **spawn** context, never fork — no
   inherited connections, sockets or Settings), applies
   `resource.setrlimit` for `RLIMIT_AS` and `RLIMIT_CPU` in the child
   before any parser library is imported, joins with a wall-clock timeout,
   kills and reaps on expiry (including under the caller's cancellation),
   and reads at most `max_chars` from the pipe. `ParseError` is a frozen
   dataclass carrying a failure kind and an integer detail — never a
   message string, never an exception object, never bytes; a killed or
   crashed child is `parse_timeout` / `parse_limit_exceeded` / `internal`.
   The limits are required keyword parameters with no defaults; the caller
   passes them from Settings. `subprocess`, `multiprocessing` and
   `resource` are imported nowhere else under `adapters/knowledge/` or
   `api/` — the static invariant behind plan §8.3 (3).
3. **Policy runs in the parent, before the child, and refuses rather than
   clamps.** `parser_policy.py`: the declared `mime_type` must be in the
   allow-list (`text/plain`, `text/markdown`, `text/csv`, `text/html`,
   `application/xml`|`text/xml`, `application/json`, `application/pdf`,
   the DOCX and XLSX OOXML types, `application/zip`); the magic bytes must
   agree with it (a polyglot or a lie is `content_type_mismatch`; an
   unknown type is `unsupported_media_type`); an encrypted PDF or DOCX is
   `content_encrypted`; a ZIP is opened only after its member sizes are
   summed against `KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES` and nested
   archives are refused (`parse_limit_exceeded`); text is decoded by a
   bounded detector and re-encoded UTF-8; HTML/XML are parsed with entity
   expansion disabled and external entities forbidden. Extracted text is
   data only. A parse whose sanitized text is empty fails the job
   `empty_extraction` before chunking — the chunkless-active trap the
   TASK-0011 409 existed to prevent stays closed after the 409 is
   withdrawn.
4. **Scanning is a port, runs before parsing, and its result is state on
   the version row.** `ports/malware_scanner.py::MalwareScanner.scan(data)
   -> ScanResult{status: clean|flagged|skipped, engine, signature_version}`
   with adapters `none` (records `skipped`; refused outside
   `development|test` unless `KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY=skip` is
   explicit) and `clamd` (INSTREAM over a socket; compose profile
   `clamd`). `record_scan_result` writes `scan_status`, `scan_engine`,
   `scan_signature_version`, `scanned_at` under the same lease guard — the
   four mutable columns of a version. A flagged file fails the job
   `malware_flagged`, is never handed to the parser, is audited
   `knowledge_source.scan_flagged`, and can no longer be downloaded
   (`409 blob_not_available`; `pending|clean|skipped` still download, so
   TASK-0011's download proofs are unchanged). An unreachable engine fails
   the job `scanner_unavailable` unless the policy is explicitly `skip`.
5. **Rescan is one more job kind on the train queue, enqueue-only, admin.**
   `POST …/versions/{vid}/rescan` inserts a `kind = 'rescan'` row naming
   the source and version; the worker runs the scan stage only and
   rewrites the scan columns. Because 0008's one-open-job-per-source index
   is kind-blind (`ON (source_id) WHERE status IN ('queued','running')`),
   an open train and an open rescan on one source are mutually exclusive
   by construction: the later enqueue is `409`, never a supersession. A
   rescan that flags an *active* version leaves it active — no automatic
   deactivation in this phase (the operator acts through TASK-0013 or a
   later disable route); the download refusal is the immediate protection.
6. **Raw bytes still have one home; the parse stage is the second and last
   reader, with one bounded exception.** `file_processing.py` is the only
   new `open_read` caller (INV-KNOW-0005's allowlist gains it in the same
   group). It buffers at most `byte_size` bytes in worker memory — a stream
   longer than the ledger's `byte_size` is rejected — to feed the scanner
   port and the parser child, then hands the repository only the sanitized
   `str`. This bounded buffering in the *worker* is recorded as the one
   exception to the streaming posture; the request path is unchanged, no
   repository insert or update takes `bytes`, and the API process imports
   neither `parser_sandbox` nor `file_processing`.
7. **Failures are additive members of the closed set and every one is
   translated.** `IngestionFailureKind` gains `malware_flagged`,
   `scanner_unavailable`, `parse_timeout`, `parse_limit_exceeded`,
   `content_encrypted`, `content_type_mismatch`, `unsupported_media_type`,
   `empty_extraction`. The plan's `content_unprocessable: encrypted` is
   rendered as the distinct kind `content_encrypted` so each persisted
   message stays static per kind (§2.1's policy: no parser text, path or
   traceback ever reaches `IngestionJob.error`).
8. **Every limit is env, fail-closed, never a literal at a call site.**
   `KNOWLEDGE_PARSE_MAX_DECOMPRESSED_BYTES`, `KNOWLEDGE_PARSE_MAX_PAGES`,
   `KNOWLEDGE_PARSE_MAX_CHARS` (≤ `KNOWLEDGE_MAX_CONTENT_CHARS`),
   `KNOWLEDGE_PARSE_TIMEOUT_S` (< `KNOWLEDGE_JOB_LEASE_SECONDS`, so a lease
   cannot expire mid-parse), `KNOWLEDGE_PARSE_MEMORY_MB`,
   `KNOWLEDGE_MALWARE_SCANNER` (`none|clamd`),
   `KNOWLEDGE_MALWARE_UNAVAILABLE_POLICY` (`refuse|skip`).

## 3. Consequences & Trade-offs

- **Positive**: a hostile file can exhaust or exploit at most a
  sacrificial child; the worker survives and moves to the next job; the
  API process never opens a file for parsing. The three §8.3 claims are
  structural proofs, not greps.
- **Positive**: the one-shot keeps the immutability posture honest —
  `content` still cannot be rewritten; it can be *filled* once, from
  empty, by one guarded site — and re-claims converge without minting
  versions.
- **Positive**: TASK-0015's fetched URL bodies cross the same sandbox
  module; the scanner port is the seam for a managed engine.
- **Negative**: one spawn per parse costs process start-up (hundreds of
  milliseconds with the parser libraries imported in the child). A warm
  pool is a later optimisation behind the same function; correctness
  first.
- **Negative**: the worker holds up to `byte_size` (≤ 25 MiB by default)
  in memory per parse. Streaming into the child would remove that at the
  cost of a second `open_read` site inside the child; rejected for this
  phase and recorded.
- **Negative**: `RLIMIT_AS` and `RLIMIT_CPU` are POSIX; the reference
  deployment is Linux containers and macOS development. *In-task
  revision 2026-08-29:* the original text ("asserts the platform supports
  both and fails closed elsewhere") was written on the assumption that
  macOS honours `RLIMIT_AS`; it does not — Darwin/arm64 refuses both
  `RLIMIT_AS` and `RLIMIT_DATA` in a fresh process, so the dev host can
  install no memory ceiling at all, and "fail closed elsewhere" would
  have made every local parse fail and the developer-loop gate hollow.
  The decision is an explicit **memory enforcement policy**
  (`KNOWLEDGE_PARSE_MEMORY_ENFORCEMENT = rlimit | none`, contracts
  §13.7): `rlimit` is the default and the only value accepted outside
  `development|test` (no escape hatch); the worker probes enforcement
  once at start and refuses to run under `rlimit` on a host that cannot
  install it; `none` skips the memory rlimit only — CPU seconds, the
  wall-clock kill, the output cap and the decompression/page/char caps
  always apply. The memory-ceiling proof is therefore an `infra` proof
  on the Linux stack, while the MemoryError → `parse_limit_exceeded`
  mapping is a unit proof everywhere. Same shape as the scanner's
  `none`: a dev-only degradation that production configuration cannot
  select.
- **Negative**: a flagged active version keeps serving its chunks until
  an operator acts; only the raw bytes are withheld. Automatic
  deactivation would be a second write site for `active_version_id`
  (INV-KNOW-0002) and is deferred with that reason.
- **Negative**: one more compose profile (`clamd`) and its signature
  volume; `none` is the offline-first default and is refused outside
  development/test unless explicitly allowed.
- **Deferred**: warm parser pool; streaming into the child; automatic
  deactivation of flagged versions; OCR; per-type parse limits.
