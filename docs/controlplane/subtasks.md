# Subtasks sidecar

`.harness/tasks/TASK-DDDD.subtasks.yaml`, next to the task record it
describes (main checkout or a worktree — see `worktrees:` in
`factory.yaml`). The harness never reads this file: its task loader glob is
anchored to `TASK-DDDD.yaml`, and nothing under `tools/harness/` globs
`*.subtasks.yaml`. It is a control-plane-only convention.

```yaml
task: TASK-0013
subtasks:
  - id: "0013.1"
    title: ...
    owned_paths: [src/..., tests/...]
    brief: .harness/briefs/TASK-0013.1.md
    agent: ...            # free text id
    model: opus|sonnet
    status: planned|running|blocked|done|failed   # CLAIM, written by the subtask's agent
    commits: [sha, ...]
    proof: [pytest node id or playwright spec, ...]
    blocking_reason: null
    blocking_reason_plain: null   # optional, one plain-English sentence for any reader
    summary_plain: ...            # optional, one plain-English sentence: what this subtask does
    updated_at: ISO-8601
```

`blocking_reason_plain` and `summary_plain` are optional CLAIM fields, same
provenance as `blocking_reason`/`title` — nobody verifies them either. When
present they render next to the technical field: `summary_plain` next to
`title`, `blocking_reason_plain` next to `blocking_reason` (and first, in the
larger type, on the `/` attention strip — the technical `blocking_reason`
follows in smaller text). Missing renders as unavailable, same as every
other claim field on this sidecar.

`status`, `blocking_reason`, `commits`, `proof` etc. are all CLAIMS — nobody
verifies them but the agent who wrote them. The control plane derives
OBSERVED facts against the same repository the owning task's record lives
in:

- `commits_resolve` — every listed sha resolves to a commit there.
- `last_commit_at` — the latest of those commits' commit dates.
- `owned_paths_touched` / offenders — for every resolvable commit, its
  `git diff-tree --name-only` output is checked against `owned_paths`
  (prefix match); any file outside every declared prefix is an offender,
  and the subtask is flagged NOT within its owned paths.

Rendered on `/t/{id}` as a SUBTASKS table (id, title, agent/model, claim
status, commit count, last commit, within-owned-paths, blocking reason),
and on `/` as a `done/total` count plus a `⚠ n blocked/failed` marker. A
subtask claiming `blocked` or `failed` also appears in the `/` attention
strip.

A missing, unreadable, or malformed sidecar renders as no subtasks (`()`)
— never an error that blanks the task page.
