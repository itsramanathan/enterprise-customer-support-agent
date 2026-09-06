"""The event read-model (design.md §5): reconstruct events, don't emit them.

v1 deliberately has no writer. Every event here is derived from git history
plus the ledger, which means the shape of an event is LEARNED from what can
actually be reconstructed before anything starts depending on a schema
(design.md §31). Phase B adds an append-only `.harness/events.jsonl` and this
read-model merges it.

Two properties are load-bearing and tested: the list is deterministic (same
repository, same event ids, same order, every run), and each event says
whether it is `observed` (git derived it) or a `claim` (a tool wrote the
timestamp into a mutable record and nothing can re-verify it).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from tools.controlplane import gitview
from tools.controlplane.derive import AGENTIC_GATE, transition_is_legal
from tools.controlplane.model import (
    Event,
    GateObservation,
    Provenance,
    Run,
    TaskState,
    Unavailable,
)

# design.md §5: ties are broken by source order, so the order of this tuple is
# part of the determinism guarantee.
_SOURCE_ORDER: tuple[str, ...] = (
    "git",
    "ledger-history",
    "gate-block",
    "invariant",
    "checkpoint",
)

# `## 2026-08-22 — the title` in .harness/checkpoints.md
_CHECKPOINT_HEADING = re.compile(r"^#{1,3}\s*(\d{4}-\d{2}-\d{2})\s*[—–-]?\s*(.*)$")

# A claim status maps to more than one derived state because the harness's
# `gated` covers both VERIFYING and AUDITING, and `complete` covers both
# VERIFIED and SHIPPED. A transition is flagged illegal only when NO pair of
# candidates is a legal edge — so an ambiguity in the vocabulary never
# manufactures a finding.
_CLAIM_STATES: dict[str, tuple[TaskState, ...]] = {
    "proposed": (TaskState.PLANNED,),
    "retrieved": (TaskState.READY,),
    "in-progress": (TaskState.RUNNING, TaskState.WAITING),
    "gated": (TaskState.VERIFYING, TaskState.AUDITING),
    "verified": (TaskState.VERIFIED,),
    "complete": (TaskState.VERIFIED, TaskState.SHIPPED),
    "abandoned": (TaskState.ABANDONED,),
}


def claim_transition_is_legal(from_claim: str, to_claim: str) -> bool:
    """Is a ledger `status:` change connected under the design.md §3 table?"""
    sources = _CLAIM_STATES.get(from_claim)
    targets = _CLAIM_STATES.get(to_claim)
    if not sources or not targets:
        # An out-of-vocabulary status is a schema finding, not a transition
        # observation; do not double-report it here.
        return True
    return any(transition_is_legal(src, dst) for src in sources for dst in targets)


@dataclass
class CommitCache:
    """Per-snapshot memo for `git show`/`diff-tree`, which are called for the
    same shas from several places (commit events, task start/end dates,
    freshness reasons)."""

    repo_root: Path
    _meta: dict[str, gitview.CommitMeta | None] = field(default_factory=dict)
    _files: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def meta(self, sha: str) -> gitview.CommitMeta | None:
        if sha not in self._meta:
            self._meta[sha] = gitview.commit_meta(self.repo_root, sha)
        return self._meta[sha]

    def files(self, sha: str) -> tuple[str, ...]:
        if sha not in self._files:
            self._files[sha] = gitview.files_changed(self.repo_root, sha)
        return self._files[sha]


def event_id(*parts: str) -> str:
    """A stable id: sha256 over the source tuple, so the same repository
    always yields the same id for the same underlying fact."""
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:32]


def _sort_key(event: Event) -> tuple[int, str, int, str]:
    # Unavailable timestamps sort last rather than crashing a comparison; every
    # producer here emits an ISO-8601 UTC string or a plain date, both of which
    # sort correctly as text.
    if isinstance(event.timestamp, Unavailable):
        return (1, "", _SOURCE_ORDER.index(event.source), event.event_id)
    return (0, event.timestamp, _SOURCE_ORDER.index(event.source), event.event_id)


def build_events(
    *,
    repo_root: Path,
    project_id: str,
    tasks: Sequence[Mapping[str, Any]],
    observations: Mapping[str, Sequence[GateObservation]],
    invariants: Sequence[Mapping[str, Any]] = (),
    checkpoints_text: str | None = None,
    branch: str | None = None,
    repository: str | None = None,
    cache: CommitCache | None = None,
) -> tuple[Event, ...]:
    """Reconstruct this project's event stream. Never raises."""
    cache = cache or CommitCache(repo_root=repo_root)
    branch_value: str | Unavailable = branch or Unavailable("branch could not be resolved")
    repo_value: str | Unavailable = repository or Unavailable("no `origin` remote configured")
    events: list[Event] = []

    def emit(
        *,
        etype: str,
        source: str,
        provenance: Provenance,
        timestamp: str | Unavailable,
        task_id: str | Unavailable,
        agent_id: str | Unavailable,
        commit_sha: str | Unavailable,
        payload: dict[str, Any],
        id_parts: Sequence[str],
    ) -> None:
        events.append(
            Event(
                event_id=event_id(project_id, etype, *id_parts),
                timestamp=timestamp,
                project_id=project_id,
                task_id=task_id,
                agent_id=agent_id,
                event_type=etype,
                repository=repo_value,
                commit_sha=commit_sha,
                branch=branch_value,
                source=source,
                provenance_kind=provenance,
                payload=payload,
            )
        )

    for task in tasks:
        task_id = str(task.get("id") or "")
        if not task_id:
            continue
        agent = task.get("agent")
        agent_id: str | Unavailable = str(agent) if agent else Unavailable("no `agent` on the record")
        rel_path = f".harness/tasks/{task_id}.yaml"

        _emit_record_history(
            emit=emit, repo_root=repo_root, cache=cache, task_id=task_id, rel_path=rel_path
        )
        _emit_task_commits(
            emit=emit, cache=cache, task_id=task_id, agent_id=agent_id, task=task
        )
        _emit_gate_events(
            emit=emit,
            cache=cache,
            task_id=task_id,
            gates=observations.get(task_id, ()),
        )

    _emit_invariant_events(emit=emit, cache=cache, invariants=invariants)
    _emit_checkpoints(emit=emit, text=checkpoints_text)

    return tuple(sorted(events, key=_sort_key))


def _emit_record_history(
    *,
    emit: Any,
    repo_root: Path,
    cache: CommitCache,
    task_id: str,
    rel_path: str,
) -> None:
    """`task.created` + `task.status_changed`, reconstructed by reading the
    record at each revision that touched it.

    Deliberately NOT by parsing `git log -p` hunks: a hunk that happens to
    contain the word `status:` inside an evidence blob would be read as a
    status change. Parsing the whole document at each revision is slower and
    correct.
    """
    added = gitview.added_commit_for_path(repo_root, rel_path)
    revisions = gitview.log_shas_for_path(repo_root, rel_path)
    previous: str | None = None

    for sha in revisions:
        text = gitview.file_at_revision(repo_root, sha, rel_path)
        if text is None:
            continue
        try:
            document = yaml.safe_load(text)
        except yaml.YAMLError:
            continue
        if not isinstance(document, dict):
            continue
        status = document.get("status")
        status_text = str(status) if status is not None else None
        meta = cache.meta(sha)
        timestamp: str | Unavailable = (
            meta.commit_date if meta else Unavailable(f"commit {sha} does not resolve")
        )
        author: str | Unavailable = (
            meta.author_name if meta else Unavailable("commit does not resolve")
        )

        if sha == added:
            emit(
                etype="task.created",
                source="git",
                provenance=Provenance.OBSERVED,
                timestamp=timestamp,
                task_id=task_id,
                agent_id=author,
                commit_sha=sha,
                payload={"status": status_text},
                id_parts=(task_id, sha),
            )
        elif status_text != previous and previous is not None:
            emit(
                etype="task.status_changed",
                source="ledger-history",
                provenance=Provenance.OBSERVED,
                timestamp=timestamp,
                task_id=task_id,
                agent_id=author,
                commit_sha=sha,
                payload={
                    "from": previous,
                    "to": status_text,
                    "author": meta.author_name if meta else None,
                    "illegal_transition": not claim_transition_is_legal(
                        previous, status_text or ""
                    ),
                },
                id_parts=(task_id, sha, previous, status_text or "?"),
            )
        previous = status_text


def _emit_task_commits(
    *,
    emit: Any,
    cache: CommitCache,
    task_id: str,
    agent_id: str | Unavailable,
    task: Mapping[str, Any],
) -> None:
    raw = task.get("commits")
    commits = [str(c) for c in raw if c] if isinstance(raw, list) else []
    disposition = task.get("commits_disposition")
    for sha in commits:
        meta = cache.meta(sha)
        if meta is None:
            emit(
                etype="commit.created",
                source="git",
                provenance=Provenance.OBSERVED,
                timestamp=Unavailable(f"commit {sha} does not resolve in this repository"),
                task_id=task_id,
                agent_id=agent_id,
                commit_sha=sha,
                payload={"unresolvable": True, "disposition": disposition},
                id_parts=(task_id, sha),
            )
            continue
        emit(
            etype="commit.created",
            source="git",
            provenance=Provenance.OBSERVED,
            timestamp=meta.author_date,
            task_id=task_id,
            agent_id=meta.author_name,
            commit_sha=meta.sha,
            payload={
                "subject": meta.subject,
                "author": meta.author_name,
                "files": list(cache.files(meta.sha)),
                "disposition": disposition,
            },
            id_parts=(task_id, meta.sha),
        )


def _emit_gate_events(
    *,
    emit: Any,
    cache: CommitCache,
    task_id: str,
    gates: Sequence[GateObservation],
) -> None:
    for gate in gates:
        if gate.status_claim is None:
            continue
        ran_at = gate.ran_at
        reviewer = gate.reviewer if isinstance(gate.reviewer, str) else None
        actor: str | Unavailable = gate.reviewer if isinstance(gate.reviewer, str) else gate.implementer

        if gate.name == AGENTIC_GATE:
            if gate.status_claim == "pass":
                emit(
                    etype="audit.passed",
                    source="gate-block",
                    provenance=Provenance.CLAIM,
                    timestamp=ran_at,
                    task_id=task_id,
                    agent_id=actor,
                    commit_sha=gate.head_sha,
                    payload={
                        "gate": gate.name,
                        "reviewer": reviewer,
                        "diff_sha256_matches": gate.diff_sha256_matches,
                    },
                    id_parts=(task_id, gate.name, str(ran_at)),
                )
            elif gate.status_claim == "fail":
                emit(
                    etype="audit.failed",
                    source="gate-block",
                    provenance=Provenance.CLAIM,
                    timestamp=ran_at,
                    task_id=task_id,
                    agent_id=actor,
                    commit_sha=gate.head_sha,
                    payload={"gate": gate.name, "reviewer": reviewer},
                    id_parts=(task_id, gate.name, str(ran_at)),
                )
        elif gate.status_claim == "pass":
            emit(
                etype="verification.passed",
                source="gate-block",
                provenance=Provenance.CLAIM,
                timestamp=ran_at,
                task_id=task_id,
                agent_id=actor,
                commit_sha=gate.head_sha,
                payload={
                    "gate": gate.name,
                    "base_sha": _plain(gate.base_sha),
                    "head_sha": _plain(gate.head_sha),
                    "reason_code": gate.reason_code,
                },
                id_parts=(task_id, gate.name, str(ran_at)),
            )
        elif gate.status_claim == "fail":
            emit(
                etype="verification.failed",
                source="gate-block",
                provenance=Provenance.CLAIM,
                timestamp=ran_at,
                task_id=task_id,
                agent_id=actor,
                commit_sha=gate.head_sha,
                payload={
                    "gate": gate.name,
                    "reason_code": gate.reason_code,
                    "failure_class": gate.failure.failure_class.value if gate.failure else None,
                },
                id_parts=(task_id, gate.name, str(ran_at)),
            )

        # Staleness is synthesized: no tool ever wrote it, and its timestamp is
        # the offending commit's date — the moment the evidence stopped being
        # bound to HEAD, not the moment anyone noticed.
        if gate.claimed_pass and gate.fresh is False and gate.offending_commit:
            meta = cache.meta(gate.offending_commit)
            emit(
                etype="verification.staled",
                source="gate-block",
                provenance=Provenance.OBSERVED,
                timestamp=(
                    meta.commit_date
                    if meta
                    else Unavailable("offending commit does not resolve")
                ),
                task_id=task_id,
                agent_id=actor,
                commit_sha=gate.offending_commit,
                payload={
                    "gate": gate.name,
                    "offending_commit": gate.offending_commit,
                    "offending_path": gate.offending_path,
                    "reason": gate.freshness_reason,
                },
                id_parts=(task_id, gate.name, gate.offending_commit, gate.offending_path or ""),
            )


def _emit_invariant_events(
    *, emit: Any, cache: CommitCache, invariants: Sequence[Mapping[str, Any]]
) -> None:
    for inv in invariants:
        inv_id = str(inv.get("id") or "")
        if not inv_id:
            continue
        sha = inv.get("last_verified_sha")
        proof = inv.get("proof") if isinstance(inv.get("proof"), dict) else {}
        proof_path = proof.get("path") if isinstance(proof, dict) else None
        if sha:
            meta = cache.meta(str(sha))
            emit(
                etype="proof.created",
                source="invariant",
                provenance=Provenance.OBSERVED if meta else Provenance.CLAIM,
                timestamp=(
                    meta.commit_date
                    if meta
                    else Unavailable(f"last_verified_sha {sha} does not resolve")
                ),
                task_id=Unavailable("invariants are not owned by one task record"),
                agent_id=Unavailable("no actor recorded on invariant stamps"),
                commit_sha=str(sha),
                payload={"invariant": inv_id, "proof_path": proof_path},
                id_parts=(inv_id, str(sha)),
            )
        if inv.get("stale") is True:
            emit(
                etype="proof.invalidated",
                source="invariant",
                provenance=Provenance.CLAIM,
                timestamp=Unavailable("the harness records `stale` without a date"),
                task_id=Unavailable("invariants are not owned by one task record"),
                agent_id=Unavailable("no actor recorded on invariant stamps"),
                commit_sha=Unavailable("not recorded"),
                payload={
                    "invariant": inv_id,
                    "proof_path": proof_path,
                    "stale_reason": inv.get("stale_reason"),
                },
                id_parts=(inv_id, "stale"),
            )


def _emit_checkpoints(*, emit: Any, text: str | None) -> None:
    if not text:
        return
    for line in text.splitlines():
        match = _CHECKPOINT_HEADING.match(line.strip())
        if match is None:
            continue
        date, title = match.group(1), match.group(2).strip()
        emit(
            etype="checkpoint",
            source="checkpoint",
            provenance=Provenance.CLAIM,
            timestamp=date,
            task_id=Unavailable("checkpoints are not bound to a task record"),
            agent_id=Unavailable("checkpoints record no actor"),
            commit_sha=Unavailable("not recorded"),
            payload={"text": title or line.strip()},
            id_parts=(date, title),
        )


def _plain(value: str | Unavailable) -> str | None:
    return value if isinstance(value, str) else None


def build_runs(*, project_id: str, events: Sequence[Event], task_ids: Sequence[str]) -> tuple[Run, ...]:
    """design.md §2: one synthetic run per task, first event to last.

    Real per-execution run ids exist only inside gitignored browser-failure
    evidence directories, so this is the honest maximum — and it is labelled
    as a limitation rather than presented as a run log.
    """
    runs: list[Run] = []
    for task_id in task_ids:
        mine = [e for e in events if e.task_id == task_id]
        stamps = [e.timestamp for e in mine if isinstance(e.timestamp, str)]
        if not stamps:
            runs.append(
                Run(
                    run_id=task_id,
                    project_id=project_id,
                    task_id=task_id,
                    started_at=Unavailable("no dated event for this task"),
                    ended_at=Unavailable("no dated event for this task"),
                    duration_seconds=Unavailable("no dated event for this task"),
                    event_ids=tuple(e.event_id for e in mine),
                )
            )
            continue
        started, ended = min(stamps), max(stamps)
        runs.append(
            Run(
                run_id=task_id,
                project_id=project_id,
                task_id=task_id,
                started_at=started,
                ended_at=ended,
                duration_seconds=_duration(started, ended),
                event_ids=tuple(e.event_id for e in mine),
            )
        )
    return tuple(runs)


def _duration(started: str, ended: str) -> int | Unavailable:
    from tools.controlplane.derive import parse_timestamp

    a, b = parse_timestamp(started), parse_timestamp(ended)
    if a is None or b is None:
        return Unavailable("a timestamp could not be parsed")
    return int((b - a).total_seconds())
