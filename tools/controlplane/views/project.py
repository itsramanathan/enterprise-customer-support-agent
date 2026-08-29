"""`/p/{pid}` — design.md §7: objective, HEAD/branch/worktrees, known agents,
recent events, commits table, tests summary, invariants."""

from __future__ import annotations

from tools.controlplane.model import Project, Factory
from tools.controlplane.views.common import cell, esc, fmt, page, state_badge, table


def render(factory: Factory, project: Project) -> str:
    worktrees = ", ".join(project.worktrees) or "(none beyond the primary checkout)"

    agent_rows = [
        [
            f'<a href="/agents/{esc(a.agent_id)}">{esc(a.agent_id)}</a>',
            esc(fmt(a.roles)),
            cell(a.status),
            cell(a.last_activity),
        ]
        for a in project.agents
    ]
    agents_table = table(["agent", "roles", "status", "last activity"], agent_rows)

    task_rows = [
        [
            f'<a href="/p/{esc(project.project_id)}/t/{esc(t.task_id)}">{esc(t.task_id)}</a>',
            esc(fmt(t.title)),
            cell(t.status_claim),
            state_badge(t.status_derived),
            cell(t.verified_commit),
        ]
        for t in project.tasks
    ]
    tasks_table = table(["id", "title", "claim", "derived", "verified sha"], task_rows)

    recent_events = list(project.events)[-25:]
    event_rows = [
        [
            cell(e.timestamp),
            esc(e.event_type),
            cell(e.task_id),
            cell(e.agent_id),
            esc(e.provenance_kind.value),
        ]
        for e in reversed(recent_events)
    ]
    events_table = table(["timestamp", "type", "task", "agent", "kind"], event_rows)

    commit_rows = []
    for t in project.tasks:
        for sha in t.commits:
            commit_rows.append([sha[:12], esc(t.task_id)])
    commits_table = table(["sha", "task"], commit_rows)

    tests_rows = []
    for t in project.tasks:
        for g in t.gates:
            counts = g.tests
            if not counts.available:
                tests_rows.append([esc(t.task_id), esc(g.name), cell(f"unavailable — {counts.reason}")])
                continue
            summary = (
                f"discovered={counts.discovered} passed={counts.passed} "
                f"failed={counts.failed} skipped={counts.skipped} errors={counts.errors}"
            )
            note = ""
            if g.failure is not None and g.failure.test_executed is False:
                note = " (DID NOT RUN — not a test failure)"
            elif g.failure is not None and g.failure.test_executed is True and g.status_claim == "fail":
                note = " (FAILED)"
            tests_rows.append([esc(t.task_id), esc(g.name), esc(summary + note)])
    tests_table = table(["task", "gate", "summary"], tests_rows)

    invariants_note = (
        '<p class="unavail">invariant records are project-level ledger data — see '
        '<a href="/invariants">/invariants</a> for the full list.</p>'
    )

    body = f"""
<h1>{esc(project.project_id)}</h1>
<p>{cell(project.description)}</p>

<div class="box">
  <div>status {state_badge(project.status)}</div>
  <div>HEAD {cell(project.current_head)} on branch {cell(project.branch)} (default {esc(project.default_branch)})</div>
  <div>worktrees: {esc(worktrees)}</div>
  <div>created {cell(project.created_at)} — updated {cell(project.updated_at)}</div>
  <div>progress: {cell(project.progress.text)}</div>
</div>

<h2>Known agents</h2>
{agents_table}

<h2>Tasks</h2>
{tasks_table}

<h2>Recent events (last 25)</h2>
{events_table}

<h2>Commits</h2>
{commits_table}

<h2>Tests summary</h2>
{tests_table}

<h2>Invariants</h2>
{invariants_note}
""".strip()

    return page(title=f"{project.project_id} — DARK FACTORY", factory=factory, body=body)
