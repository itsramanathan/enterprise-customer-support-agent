"""Build the whole `Factory` snapshot — the fast path (design.md §6).

Fast means YAML plus git only: no test runs, no `check.run_all`. The slow
verification engine is a separate, cached, optional overlay (`verifier.py`)
whose result is attached here when it is available and rendered as
`unavailable` with a reason when it is not.

This module writes nothing. It imports only readers from `tools.harness`
(`_store`'s loaders and `_gate_provenance`'s freshness rules), and
`tests/controlplane/test_no_writes.py` enforces that mechanically.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from tools.controlplane import derive, events as events_mod, gitview, ledger
from tools.controlplane.model import (
    CONTROL_PLANE_LIMITATIONS,
    Agent,
    AnalysisSummary,
    AttentionItem,
    EvidenceItem,
    Factory,
    GateObservation,
    HealthMetrics,
    Limitation,
    Progress,
    Project,
    Provenance,
    RiskSummary,
    Task,
    TaskState,
    Unavailable,
    VerifierResult,
    Verification,
)

VERIFIER_NOT_RUN = VerifierResult(
    available=False,
    reason="verification engine has not run for this snapshot (fast path only)",
)

# design.md §3: states a human must act on, worst first — the /attention queue.
_ATTENTION_STATES: tuple[TaskState, ...] = (
    TaskState.NEEDS_HUMAN,
    TaskState.BLOCKED,
    TaskState.FAILED,
)


def build_snapshot(
    *,
    repo_root: Path,
    factory_config: ledger.FactoryConfig | None = None,
    verifier: VerifierResult | None = None,
    mode: str = "live",
) -> Factory:
    """The fast path. `repo_root` is always explicit — nothing here knows or
    guesses which checkout it was imported from."""
    repo_root = Path(repo_root).resolve()
    config = factory_config or ledger.load_factory_config(repo_root)
    verification = verifier or VERIFIER_NOT_RUN

    projects = tuple(
        _build_project(project_config=pc, verifier=verification) for pc in config.projects
    )
    return Factory(
        as_of=datetime.now(timezone.utc).isoformat(),
        projects=projects,
        limitations=CONTROL_PLANE_LIMITATIONS,
        verification=verification,
        mode=mode,
        notes=config.notes,
    )


def _build_project(*, project_config: ledger.ProjectConfig, verifier: VerifierResult) -> Project:
    root = project_config.root
    load_errors: list[str] = []

    if not gitview.is_git_repo(root):
        load_errors.append(f"{root} is not a readable git repository")

    data = ledger.load_project_ledger(project_config.harness_dir)
    load_errors.extend(data.errors)

    head = gitview.current_head(root)
    branch = gitview.current_branch(root)
    remote = gitview.remote_url(root)
    cache = events_mod.CommitCache(repo_root=root)

    default_branch_head = gitview.resolve(root, project_config.default_branch)

    observations: dict[str, tuple[GateObservation, ...]] = {}
    tasks: list[Task] = []
    for record in data.tasks:
        task_id = str(record.get("id") or "")
        if not task_id:
            load_errors.append("a task record has no `id` and was skipped")
            continue
        gates = _observe_gates(record, current_head=head, repo_root=root)
        observations[task_id] = gates
        tasks.append(
            _build_task(
                record=record,
                project_id=project_config.project_id,
                gates=gates,
                repo_root=root,
                cache=cache,
                default_branch_head=default_branch_head,
                risk=data.risks.get(task_id),
                analysis=data.analyses.get(task_id),
                verifier=verifier,
            )
        )

    project_events = events_mod.build_events(
        repo_root=root,
        project_id=project_config.project_id,
        tasks=data.tasks,
        observations=observations,
        invariants=data.invariants,
        checkpoints_text=data.checkpoints_text,
        branch=branch,
        repository=remote,
        cache=cache,
    )
    runs = events_mod.build_runs(
        project_id=project_config.project_id,
        events=project_events,
        task_ids=[t.task_id for t in tasks],
    )

    states = [t.status_derived for t in tasks]
    first = gitview.first_commit(root)
    first_meta = cache.meta(first) if first else None
    head_meta = cache.meta(head) if head else None

    return Project(
        project_id=project_config.project_id,
        name=project_config.name,
        description=_project_description(data.kickoff),
        root=str(root),
        repository=remote or Unavailable("no `origin` remote configured"),
        current_head=head or Unavailable("HEAD could not be resolved"),
        branch=branch or Unavailable("branch could not be resolved"),
        default_branch=project_config.default_branch,
        worktrees=gitview.worktrees(root),
        status=derive.project_status(states),
        tasks=tuple(tasks),
        agents=_build_agents(project_config.project_id, data.tasks, observations),
        events=project_events,
        runs=runs,
        progress=_progress(states),
        created_at=first_meta.commit_date if first_meta else Unavailable("no commits"),
        updated_at=head_meta.commit_date if head_meta else Unavailable("HEAD does not resolve"),
        limitations=_build_limitations(data.limitations),
        attention=_build_attention(project_config.project_id, tasks),
        evidence=_build_evidence(data.risks, root),
        health=_build_health(tasks),
        next_planned_note=_next_planned_note(data.kickoff, tasks),
        load_errors=tuple(load_errors),
    )


# --- tasks --------------------------------------------------------------


def _observe_gates(
    record: Mapping[str, Any], *, current_head: str | None, repo_root: Path
) -> tuple[GateObservation, ...]:
    raw_gates = record.get("gates")
    gates = raw_gates if isinstance(raw_gates, dict) else {}
    observed = [
        derive.observe_gate(
            name=name,
            raw=gates.get(name) if isinstance(gates.get(name), dict) else None,
            required=True,
            current_head=current_head,
            repo_root=repo_root,
        )
        for name in derive.REQUIRED_GATE_NAMES
    ]
    # A gate block the harness does not require is still displayed, marked
    # not-required, rather than silently dropped.
    for name, block in gates.items():
        if name in derive.REQUIRED_GATE_NAMES or not isinstance(block, dict):
            continue
        observed.append(
            derive.observe_gate(
                name=str(name),
                raw=block,
                required=False,
                current_head=current_head,
                repo_root=repo_root,
            )
        )
    return tuple(observed)


def _build_task(
    *,
    record: Mapping[str, Any],
    project_id: str,
    gates: Sequence[GateObservation],
    repo_root: Path,
    cache: events_mod.CommitCache,
    default_branch_head: str | None,
    risk: Mapping[str, Any] | None,
    analysis: Mapping[str, Any] | None,
    verifier: VerifierResult,
) -> Task:
    task_id = str(record["id"])
    rel_path = f".harness/tasks/{task_id}.yaml"
    raw_commits = record.get("commits")
    commits = tuple(str(c) for c in raw_commits if c) if isinstance(raw_commits, list) else ()

    reachable = _reachable_from_default_branch(repo_root, commits, default_branch_head)
    status_claim = record.get("status")
    findings = verifier.findings_by_record.get(task_id, ())

    derived = derive.derive_task_state(
        status_claim=str(status_claim) if status_claim is not None else None,
        gates=gates,
        commits_reachable_from_default_branch=reachable,
        blocking_findings=findings,
    )

    started_at: str | Unavailable = Unavailable("no commits recorded on this task")
    if commits:
        meta = cache.meta(commits[0])
        started_at = (
            meta.author_date
            if meta
            else Unavailable(f"first recorded commit {commits[0]} does not resolve")
        )

    return Task(
        task_id=task_id,
        project_id=project_id,
        title=_maybe(record.get("title"), "record has no `title`"),
        objective=_maybe(record.get("user_outcome"), "record has no `user_outcome`"),
        phase=_maybe(record.get("phase"), "record has no `phase`"),
        status_claim=_maybe(status_claim, "record has no `status`"),
        status_derived=derived.state,
        derived_reason=derived.reason,
        assigned_agent=_maybe(record.get("agent"), "record names no agent"),
        created_at=_maybe(record.get("created_at"), "record has no `created_at`"),
        updated_at=_maybe(record.get("updated_at"), "record has no `updated_at`"),
        started_at=started_at,
        completed_at=_completed_at(repo_root, rel_path, cache),
        current_commit=(
            commits[-1] if commits else Unavailable("no commits recorded on this task")
        ),
        verified_commit=_verified_commit(gates, repo_root),
        last_activity=_last_activity(record, gates, repo_root, rel_path, cache),
        blocking_reason=(
            derived.reason
            if derived.state
            in (TaskState.BLOCKED, TaskState.FAILED, TaskState.NEEDS_HUMAN, TaskState.STALE)
            else Unavailable("task is not blocked")
        ),
        gates=tuple(gates),
        risk=_risk_summary(risk),
        analysis=_analysis_summary(analysis),
        reconciliation_present=isinstance(record.get("reconciliation"), dict),
        commits=commits,
        regate_count=gitview.count_commits_matching_subject(
            repo_root, rf"harness\(gates\): {task_id}", rel_path
        ),
        failure=derived.failure,
        offending_commit=derived.offending_commit,
        offending_path=derived.offending_path,
        affected_gates=tuple(g.name for g in derived.affected_gates),
        blocking_findings=tuple(findings),
    )


def _reachable_from_default_branch(
    repo_root: Path, commits: Sequence[str], default_branch_head: str | None
) -> bool | None:
    """Tri-state: None when the default branch does not resolve locally.

    A branch that exists only on a remote, or a fixture repo with no `dev`,
    must render as "not observed on the default branch" — never as SHIPPED,
    and never as a crash.
    """
    if default_branch_head is None or not commits:
        return None
    return all(gitview.is_ancestor(repo_root, sha, default_branch_head) for sha in commits)


def _verified_commit(gates: Sequence[GateObservation], repo_root: Path) -> str | Unavailable:
    """design.md §2: the oldest gate `head_sha` when every required gate is a
    fresh provenance-complete pass; otherwise unavailable."""
    required = [g for g in gates if g.required]
    if not required or not all(g.fresh_pass for g in required):
        return Unavailable("not every required gate is a fresh provenance-complete pass")
    shas = [g.head_sha for g in required if isinstance(g.head_sha, str)]
    if not shas:
        return Unavailable("no gate records a head_sha")
    oldest = shas[0]
    for sha in shas[1:]:
        if gitview.is_ancestor(repo_root, sha, oldest):
            oldest = sha
    if gitview.resolve(repo_root, oldest) is None:
        return Unavailable(f"recorded head_sha {oldest} does not resolve in this repository")
    return oldest


def _completed_at(
    repo_root: Path, rel_path: str, cache: events_mod.CommitCache
) -> str | Unavailable:
    """The commit date of the ledger commit that FIRST set status to a done
    value — read from the record's own git history, not from a mutable field."""
    import yaml

    for sha in gitview.log_shas_for_path(repo_root, rel_path):
        text = gitview.file_at_revision(repo_root, sha, rel_path)
        if text is None:
            continue
        try:
            document = yaml.safe_load(text)
        except yaml.YAMLError:
            continue
        if isinstance(document, dict) and document.get("status") in ("verified", "complete"):
            meta = cache.meta(sha)
            if meta is not None:
                return meta.commit_date
    return Unavailable("no ledger revision of this record has ever claimed verified/complete")


def _last_activity(
    record: Mapping[str, Any],
    gates: Sequence[GateObservation],
    repo_root: Path,
    rel_path: str,
    cache: events_mod.CommitCache,
) -> str | Unavailable:
    candidates: list[str | None] = [
        str(record["updated_at"]) if record.get("updated_at") else None
    ]
    for gate in gates:
        if isinstance(gate.ran_at, str):
            candidates.append(gate.ran_at)
    revisions = gitview.log_shas_for_path(repo_root, rel_path)
    if revisions:
        meta = cache.meta(revisions[-1])
        if meta is not None:
            candidates.append(meta.commit_date)
    return derive.latest_timestamp(candidates)


def _risk_summary(risk: Mapping[str, Any] | None) -> RiskSummary:
    if not risk:
        return RiskSummary(present=False)
    surfaces = risk.get("surfaces")
    surface_list = [s for s in surfaces if isinstance(s, dict)] if isinstance(surfaces, list) else []
    blocking = accepted = deferred = verified = 0
    for surface in surface_list:
        evidence = surface.get("evidence")
        if not isinstance(evidence, list):
            continue
        for item in evidence:
            if not isinstance(item, dict):
                continue
            disposition = item.get("disposition")
            if disposition == "blocking":
                blocking += 1
            elif disposition == "accepted-risk":
                accepted += 1
            elif disposition == "deferred":
                deferred += 1
            if item.get("verified_sha"):
                verified += 1
    production = risk.get("production_impacting")
    return RiskSummary(
        present=True,
        surfaces=len(surface_list),
        production_impacting=production if isinstance(production, bool) else None,
        blocking_claims=blocking,
        accepted_risk_claims=accepted,
        deferred_claims=deferred,
        verified_claims=verified,
    )


def _analysis_summary(analysis: Mapping[str, Any] | None) -> AnalysisSummary:
    if not analysis:
        return AnalysisSummary(present=False)
    attestation = analysis.get("reviewer_attestation")
    attestation = attestation if isinstance(attestation, dict) else {}
    agreed = attestation.get("agreed")
    return AnalysisSummary(
        present=True,
        tier=_maybe(analysis.get("tier"), "analysis record has no `tier`"),
        kind=_maybe(analysis.get("kind"), "analysis record has no `kind`"),
        attested=agreed if isinstance(agreed, bool) else None,
        attestation_reviewer=_maybe(attestation.get("reviewer"), "no reviewer attestation"),
        attestation_head_sha=_maybe(attestation.get("head_sha"), "no reviewer attestation"),
    )


# --- agents -------------------------------------------------------------


def _build_agents(
    project_id: str,
    records: Sequence[Mapping[str, Any]],
    observations: Mapping[str, Sequence[GateObservation]],
) -> tuple[Agent, ...]:
    """Agents are keyed (project_id, agent_id): the same free-text id in two
    projects is two agents, because nothing makes them one process."""
    roles: dict[str, set[str]] = {}
    task_ids: dict[str, set[str]] = {}

    def note(agent_id: str | None, role: str, task_id: str) -> None:
        if not agent_id:
            return
        roles.setdefault(agent_id, set()).add(role)
        task_ids.setdefault(agent_id, set()).add(task_id)

    for record in records:
        task_id = str(record.get("id") or "")
        if not task_id:
            continue
        agent = record.get("agent")
        note(str(agent) if agent else None, "executor", task_id)
        for gate in observations.get(task_id, ()):
            if isinstance(gate.implementer, str):
                note(gate.implementer, "executor", task_id)
            if isinstance(gate.reviewer, str):
                note(gate.reviewer, "reviewer", task_id)

    ordered_roles = ("executor", "reviewer", "verifier")
    return tuple(
        Agent(
            agent_id=agent_id,
            project_id=project_id,
            task_ids=tuple(sorted(task_ids[agent_id])),
            roles=tuple(r for r in ordered_roles if r in roles[agent_id]),
        )
        for agent_id in sorted(roles)
    )


# --- evidence, limitations, attention, health ---------------------------


def _build_evidence(
    risks: Mapping[str, Mapping[str, Any]], repo_root: Path
) -> tuple[EvidenceItem, ...]:
    items: list[EvidenceItem] = []
    for task_id, risk in sorted(risks.items()):
        surfaces = risk.get("surfaces")
        if not isinstance(surfaces, list):
            continue
        for surface in surfaces:
            if not isinstance(surface, dict):
                continue
            evidence = surface.get("evidence")
            if not isinstance(evidence, list):
                continue
            for entry in evidence:
                if not isinstance(entry, dict):
                    continue
                proof = entry.get("proof")
                proof_text = str(proof) if proof else None
                items.append(
                    EvidenceItem(
                        claim=str(entry.get("claim", "(no claim text)")),
                        kind=str(entry.get("kind", "unknown")),
                        provenance=(
                            Provenance.VERIFIED if entry.get("verified_sha") else Provenance.CLAIM
                        ),
                        source=f"{task_id}.risk.yaml#{surface.get('id', '?')}",
                        proof=_maybe(proof_text, "no proof recorded for this claim"),
                        proof_exists=_proof_exists(repo_root, proof_text),
                        disposition=_maybe(entry.get("disposition"), "no disposition recorded"),
                        required_by=_maybe(entry.get("required_by"), "no required_by recorded"),
                        verified_sha=_maybe(
                            entry.get("verified_sha"), "risk.py verify has not stamped this claim"
                        ),
                        task_id=task_id,
                    )
                )
    return tuple(items)


def _proof_exists(repo_root: Path, proof: str | None) -> bool | None:
    """Does the FILE half of a `path::nodeid` proof reference exist?

    Only the file is checked: confirming the node id would mean collecting the
    test, which is the verifier's job, not the fast path's.
    """
    if not proof:
        return None
    path_part = proof.split("::", 1)[0].strip()
    if not path_part:
        return None
    return (repo_root / path_part).exists()


def _build_limitations(recorded: Sequence[Mapping[str, Any]]) -> tuple[Limitation, ...]:
    out: list[Limitation] = []
    for entry in recorded:
        identifier = entry.get("id")
        if not identifier:
            continue
        disposition = entry.get("disposition")
        out.append(
            Limitation(
                id=str(identifier),
                title=str(entry.get("title", "(no title)")),
                source="sanctioned-exceptions",
                disposition=_maybe(
                    ", ".join(sorted(disposition)) if isinstance(disposition, dict) else disposition,
                    "no disposition recorded",
                ),
                owner=_maybe(entry.get("owner"), "no owner recorded"),
                recorded_at=_maybe(entry.get("recorded_at"), "no date recorded"),
            )
        )
    return tuple(out)


def _build_attention(project_id: str, tasks: Sequence[Task]) -> tuple[AttentionItem, ...]:
    """design.md §13 — five questions, each answered or explicitly unavailable."""
    items: list[AttentionItem] = []
    for state in _ATTENTION_STATES:
        for task in tasks:
            if task.status_derived is not state:
                continue
            items.append(
                AttentionItem(
                    task_id=task.task_id,
                    project_id=project_id,
                    what_happened=task.derived_reason,
                    why_unresolvable=(
                        "the control plane observes only; it cannot re-run a gate, edit a "
                        "record, or decide a policy question"
                    ),
                    what_was_tried=(
                        f"{task.regate_count} re-gate commit(s) touch this record"
                        if isinstance(task.regate_count, int)
                        else Unavailable("no run log exists to say what was tried")
                    ),
                    decision_required=_decision_for(state),
                    if_nothing_is_done=(
                        "the task's recorded status keeps asserting more than its evidence "
                        "supports, and the ledger stays exit-1"
                    ),
                    severity=state.value,
                )
            )
    return tuple(items)


def _decision_for(state: TaskState) -> str:
    if state is TaskState.BLOCKED:
        return "restore the missing infrastructure or runner, then re-gate"
    if state is TaskState.FAILED:
        return "fix the failure the gate recorded, then re-gate"
    return "reconcile the record with its evidence: re-gate, or correct the status by hand"


def _build_health(tasks: Sequence[Task]) -> HealthMetrics:
    stale = sum(1 for t in tasks if t.status_derived is TaskState.STALE)
    needs_human = sum(1 for t in tasks if t.status_derived is TaskState.NEEDS_HUMAN)
    total = len(tasks)
    return HealthMetrics(
        tasks_total=total,
        tasks_stale=stale,
        tasks_needs_human=needs_human,
        stale_rate_text=(
            f"{stale} of {total} ledger tasks are STALE"
            if total
            else "no ledger tasks to measure"
        ),
        regate_counts={t.task_id: t.regate_count for t in tasks},
        human_intervention_count=needs_human,
    )


def _next_planned_note(
    kickoff: Mapping[str, Any] | None, tasks: Sequence[Task]
) -> str | Unavailable:
    if not kickoff:
        return Unavailable("no kickoff.yaml to name a next task")
    known = {t.task_id for t in tasks}
    active = kickoff.get("active_tasks")
    named = [str(a) for a in active if a] if isinstance(active, list) else []
    missing = [name for name in named if name not in known]
    if not missing:
        return Unavailable("kickoff.yaml names no task without a ledger record")
    return (
        "scope beyond the ledger unknown; next planned: "
        + ", ".join(f"{name} (no record)" for name in missing)
    )


def _project_description(kickoff: Mapping[str, Any] | None) -> str | Unavailable:
    if not kickoff:
        return Unavailable("no kickoff.yaml in this project's ledger")
    project = kickoff.get("project")
    return _maybe(project, "kickoff.yaml records no `project`")


def _progress(states: Sequence[TaskState]) -> Progress:
    return derive.progress(states)


def _maybe(value: Any, reason: str) -> Any:
    if value in (None, ""):
        return Unavailable(reason)
    return str(value)


# --- the verification panel (design.md §11) -----------------------------


def verification_for(project: Project, task_id: str) -> Verification:
    """The §11 panel for one task: is its evidence still bound to HEAD?"""
    matches = [t for t in project.tasks if t.task_id == task_id]
    if not matches:
        return Verification(
            current_head=project.current_head,
            verified_sha=Unavailable("no such task in this project"),
            status="NONE",
            reason=f"{task_id} has no record in this project's ledger",
        )
    task = matches[0]
    required = [g for g in task.gates if g.required]
    recorded = [g for g in required if g.status_claim is not None]

    if not recorded:
        return Verification(
            current_head=project.current_head,
            verified_sha=Unavailable("no gate has ever recorded a result for this task"),
            status="NONE",
            reason="no gate block on this record has a status",
        )

    stale = [g for g in required if g.claimed_pass and g.fresh is False]
    if stale:
        first = stale[0]
        detail = (
            f"commit `{first.offending_commit}` touches `{first.offending_path}`, "
            "which is not attestation-only"
            if first.offending_commit and first.offending_path
            else first.freshness_reason
        )
        return Verification(
            current_head=project.current_head,
            verified_sha=first.head_sha,
            status="STALE",
            reason=detail,
            affected_evidence=tuple(g.name for g in stale),
            unaffected_evidence=tuple(g.name for g in required if g not in stale),
        )

    if all(g.fresh_pass for g in required):
        return Verification(
            current_head=project.current_head,
            verified_sha=task.verified_commit,
            status="FRESH",
            reason="every required gate is a provenance-complete pass bound to current HEAD",
            unaffected_evidence=tuple(g.name for g in required),
        )

    broken = [g for g in required if not g.valid_pass]
    return Verification(
        current_head=project.current_head,
        verified_sha=Unavailable("no gate set constitutes a verified state"),
        status="BROKEN",
        reason=(
            "gate provenance is incomplete or a gate is not a pass: "
            + ", ".join(f"{g.name} ({g.status_claim})" for g in broken)
        ),
        affected_evidence=tuple(g.name for g in broken),
    )
