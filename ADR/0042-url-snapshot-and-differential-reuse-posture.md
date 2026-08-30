# ADR 0042: URL Snapshot & Differential Reuse Posture

- **Status**: Accepted
- **Date**: 2026-08-30
- **Deciders**: Phase 2 remaining-work planning (TASK-0015)
- **Component**: Knowledge Module (URL sources), Retrieval, Platform Runtime
- **Relates To**: [ADR 0003](0003-document-ingestion-sync-strategy.md), [ADR 0037](0037-pgvector-reference-retrieval-store-and-ingestion-port.md), [ADR 0038](0038-durable-job-execution-and-worker-posture.md), [ADR 0039](0039-blob-ledger-and-file-storage-posture.md), [ADR 0040](0040-outbound-fetch-and-url-security-posture.md), [ADR 0041](0041-isolated-parser-and-file-processing-posture.md), `docs/specs/phase2-contracts.md` §14 / §14.12 / §15, `docs/phase2-remaining-plan.md` §7, §9

*Numbering note: `ADR/0041` is the highest accepted decision record, so this
one is 0042. `docs/phase2-remaining-plan.md` §7's reference to "ADR 0039" for
the fetch posture is stale — 0039 is TASK-0011's blob ledger and the fetch
posture is ADR 0040. This ADR does not revise 0040; it is the first consumer
of it.*

*Scope note: this ADR decides what a crawl **produces and guarantees**. What a
crawl is **allowed to fetch** — resolution, the address policy, pinning,
redirects, robots, sitemaps — is ADR 0040 and is not reopened here.*

---

## 1. Context & Problem Statement

Every knowledge source the system has held is written once and is then inert.
Text is pasted. A Q&A pair is typed. A file is uploaded (ADR 0039) and parsed
in a sacrificial child process (ADR 0041). In each case the bytes arrive once,
the system decides what they mean once, and nothing changes afterwards unless
a person acts.

A website is the first source that **changes underneath us**. Nobody tells the
service that a page was edited, that a section was deleted, or that a URL now
404s. The system finds out only by looking again, and looking again is a
scheduled job that will run hundreds of times over a corpus's life.

That single difference invalidates the design the other three source types
share. The question this decision must answer is **not** "how do we fetch
pages" — ADR 0040 answered that, completely and separately. It is:

> **What is the unit of atomicity for a re-crawl, and what does a sync
> guarantee about the corpus before and after it?**

Every naive answer has a specific, nameable failure:

- **Re-crawl and replace the source's content.** History is destroyed, so "what
  did this page say when we answered that question in March" becomes
  unanswerable — and the replacement races with any retrieval in flight, which
  can then read a half-written corpus.
- **Re-embed everything on every sync.** Embeddings are not a pure function of
  text over time: the provider, the model and its version all move. An
  unchanged page would therefore get *different* vectors on every nightly sync
  and would silently change its retrieval behaviour without anyone changing
  it. Cost is the visible objection; non-determinism is the real one.
- **Delete what vanished** (`DELETE FROM knowledge_chunks WHERE page…`). This
  destroys evidence, cannot be rolled back, and races with an in-flight
  retrieval — a query running during the delete sees a corpus that never
  existed at any single moment.
- **All-or-nothing failure.** One flaky page freezes the entire corpus. A
  40-page site with a single intermittent 503 would never sync again.

Underneath all four is one confusion: treating a `SourceVersion` for a URL
source as a **body** — the same shape that works perfectly for text, Q&A and
files — when what a crawl actually produces is a **set of things observed at a
point in time**.

---

## 2. Decision

### 2.1 A URL `SourceVersion` is a snapshot, not a body

It stores **no** concatenated content. It is a membership set over page
versions (`docs/specs/phase2-contracts.md` §15.1).

### 2.2 Identity is separated from content

`knowledge_pages` holds a page's stable identity — `(source_id,
canonical_url)`, unique, with `first_seen_at` — and survives every crawl.
`knowledge_page_versions` holds immutable content: `fetched_at`,
`http_status`, `content_sha256`, the sanitized text, `byte_size`. It has no
status column, and therefore **every** column is immutable after insert; a
changed page produces a new row, never an update. Its own guard trigger
enforces this (§15.2).

**Why separate them.** A single row carrying "the page, currently" makes two
things impossible at once. First, "what did this page say in March" — the
question an audit of a past answer *is* — becomes unanswerable, because the
March text was overwritten in April. Second, removal becomes a destructive
`UPDATE` or `DELETE`, which is precisely the operation that cannot be made
atomic with a concurrent read. Splitting them makes every snapshot an
immutable, auditable set, and makes both problems disappear rather than be
managed.

A page version's lifetime is deliberately **not** tied to any snapshot's
activity: rows are never deleted, expired or garbage-collected when the
snapshot that created them is superseded. Without that rule, §2.3's reuse and
§2.5's carry-forward would create dangling members, since a version reused into
snapshot *N+3* may have been created by snapshot *N*.

### 2.3 Reuse is by reference, and by content hash

For each fetched page, `content_sha256` over the **sanitized extracted text**
is compared against that page's version in the active snapshot. Equal means
the new snapshot gets a **membership row only**, pointing at the existing
version, and the page's chunks are copied inside the database with the same
`page_version_id`, text and embedding vector. Different or new means a new
version row, new chunks, and only those chunks are embedded.

**Why by reference and not by re-embedding.** Cost is the obvious reason and
the weak one. The strong one is behavioural determinism: re-embedding
unchanged text produces different vectors whenever the provider or model
changes, so an unchanged page would silently change what it matches on every
nightly sync. Reuse by reference is what makes *"the content did not change"*
mean *"the retrieval behaviour did not change"*. That is a property a
re-embedding design cannot offer at any price, and it is the reason this is a
correctness decision rather than an optimisation.

### 2.4 A removed page is handled by absence

A page that vanished from the site is simply **not a member** of the new
snapshot. No row is mutated, no chunk is deleted, nothing is marked. Because
activation of the new snapshot is the **existing compare-and-swap** on
`active_version_id`, the removal is atomic with activation: a reader holds one
`active_version_id` for the duration of its query and sees one consistent
snapshot, before or after, never a mixture.

`knowledge_pages.tombstoned_at` exists for the UI and is a **hint only**. It
MUST NOT gate retrieval. Membership is the sole authority (§15.4). The two are
representations of one fact, and allowing both to decide retrievability would
be a split brain in which a UI-set flag and a membership row could disagree
with no rule saying which wins.

### 2.5 A per-page failure is not a snapshot failure

A page whose fetch fails keeps its **previous** page version in the new
snapshot, by the same membership mechanism as reuse, and is reported in
`progress.page_failures` with a translated `error_kind` from a closed
vocabulary — never a raw exception string, never a resolved address. Up to
`KNOWLEDGE_CRAWL_PAGE_ATTEMPTS` attempts with exponential backoff per page; a
`FetchRefused` is a policy decision and is never retried.

The snapshot fails only on: seed-fetch failure, all pages failing, or the
wall-clock cap being exceeded (§15.8).

### 2.6 One write path for sync state, with bounded backoff

`record_sync_outcome` is the single writer of `next_sync_at`,
`last_sync_error` and `consecutive_sync_failures`, and it owns the backoff
arithmetic: 1 h → 4 h → 24 h on successive failures; success resets the
counter, clears the error and schedules `now + schedule_hours` (§15.9). The
worker and the sync route both call it and neither reimplements it, so they
cannot disagree.

### 2.7 The due set excludes files by predicate

`source_type = 'url'` in the due-set query is the mechanism that stops files
being re-synced, not a convention (§15.7). Files do not change externally;
`rescan` (malware, ADR 0041) remains the only scheduled file job.

### 2.8 `agent_sync` names a request, not a job

`POST …/knowledge/sync` fans out directly to one `source_sync` row per
eligible source and **persists no `agent_sync` row**. There is therefore no
half-finished fan-out for a worker to claim and resume after a crash, and no
second code path in which the same fan-out could be performed differently
(§15.6).

---

## 3. Consequences & Trade-offs

### 3.1 What this buys

- A past answer can be audited against the exact text that produced it,
  because that text was never overwritten.
- An unchanged page behaves identically after a sync — including after an
  embedding-provider change, which would otherwise silently reshuffle
  retrieval for the whole corpus.
- Removal and addition are atomic with activation, and a retrieval in flight
  during a sync sees one snapshot.
- A partially reachable site stays 39/40 fresh and says which page is stale,
  instead of going entirely stale in silence.

### 3.2 The cost we are accepting, stated plainly

**A page that fails on every sync keeps serving indefinitely-old content while
appearing to be "in" the snapshot.** Its previous version is carried forward
every time, so a reader of the corpus cannot tell from the snapshot alone that
the page has not been successfully fetched in six weeks. The content is not
wrong — it is simply old, and its `fetched_at` says so — but the snapshot's
membership does not distinguish "fetched today, unchanged" from "not fetched
at all, carried forward".

The mitigation is **surface, not silent removal**: every failure is reported in
`progress.page_failures` on the job, and the source shows `last_sync_error`
with the escalating backoff of §2.6. Automatically dropping a page after *k*
consecutive failures was considered and rejected — a site behind a flapping CDN
would lose its corpus to a transient outage, which is a worse and far less
visible failure than serving text that is dated and labelled with its date. If
operators later need it, an explicit staleness threshold is a new decision with
its own record, not something to infer from this one.

### 3.3 Other costs

- **Storage grows monotonically.** Page versions are never deleted, so a
  frequently-changing page accumulates rows. This is the price of the audit
  property in §2.2 and is accepted for Phase 2; retention is not decided here.
- **Retrieval gains a join and an `EXISTS`.** The membership test adds work to
  the hot path, and its `page_version_id IS NULL` arm is load-bearing —
  omitting it silently removes every text, Q&A and file source from retrieval.
  That is exactly why it carries its own proof (§15.12).
- **Chunks are duplicated per snapshot even when copied by reference.** A
  reused page's chunk rows are re-inserted for the new `source_version_id`
  (carrying the same `page_version_id`, text and vector) rather than shared.
  This keeps `knowledge_chunks`' existing `(source_version_id, ordinal)` key
  and retrieval query shape untouched, at the cost of row count. Sharing chunk
  rows across snapshots was rejected as a larger change to an already-proven
  retrieval path.
- **`crawl_config` is persisted here but validated in TASK-0016.** Migration
  `0011` adds the column because a crawl cannot start without its seeds; route
  validation and CRUD remain TASK-0016's (`docs/phase2-remaining-plan.md`
  §8.1). Until then the column is written only by seeds and fixtures, never
  from a request.

### 3.4 Alternatives rejected

| Alternative | Why rejected |
|---|---|
| A URL `SourceVersion` stores a concatenated body, like text/Q&A/file | Makes per-page identity, per-page provenance and per-page failure inexpressible; a citation could name the source but never the page. |
| Re-crawl and replace the source's content in place | Destroys history and races with in-flight retrieval — the two failures §1 opens with. |
| Re-embed every page on every sync | Non-deterministic across provider/model changes: an unchanged page silently changes its retrieval behaviour. Rejected on correctness before cost. |
| `DELETE FROM knowledge_chunks WHERE page…` for a vanished page | Destroys evidence, is not rollbackable, and races with a concurrent read. Absence-from-membership achieves the same visible effect atomically. |
| `tombstoned_at` gates retrieval | Two authorities for one fact; a UI write could then change what is retrievable, and the flag and the membership row could disagree with no tie-break. |
| All-or-nothing snapshot failure | One 503 on a 40-page site means the site never syncs again; the operator disables the schedule and the corpus goes stale silently. |
| Drop a page after *k* consecutive failures | A flapping CDN would cost a tenant its corpus. Deferred to an explicit staleness decision if it is ever needed (§3.2). |
| Persist an `agent_sync` job row and fan out inside the worker | Adds a claimable job whose crash leaves a half-finished fan-out to resume, and a second place the fan-out could be implemented differently, for no capability. |
| Route the embedding adapter through `SafeHttpFetcher` | The two callers want opposite address policies; see §14.12 — this ADR does not reopen ADR 0040, it records the one narrow exemption alongside it. |
| Compute backoff at each call site (worker and route) | Two implementations of one rule is how they come to disagree; §2.6 gives it one write path. |
