"""`/` — design.md §7: "what is done, what is left."

Counters, a project table, the full task ledger (every task: id, title,
claim status, derived state, verified sha, last activity, attention), and
the "next planned" note sourced from the snapshot, never invented here.
"""

from __future__ import annotations

from tools.controlplane.model import Factory, TaskState
from tools.controlplane.views.common import cell, esc, fmt, page, state_badge, table

_ATTENTION = {TaskState.NEEDS_HUMAN, TaskState.BLOCKED, TaskState.FAILED, TaskState.STALE}


def render(factory: Factory) -> str:
    all_tasks = [(p, t) for p in factory.projects for t in p.tasks]

    counters = {
        "projects": len(factory.projects),
        "running": sum(1 for _p, t in all_tasks if t.status_derived is TaskState.RUNNING),
        "blocked": sum(1 for _p, t in all_tasks if t.status_derived is TaskState.BLOCKED),
        "verifying": sum(1 for _p, t in all_tasks if t.status_derived is TaskState.VERIFYING),
        "needs_human": sum(1 for _p, t in all_tasks if t.status_derived is TaskState.NEEDS_HUMAN),
        "stale": sum(1 for _p, t in all_tasks if t.status_derived is TaskState.STALE),
        "verified_or_shipped": sum(
            1
            for _p, t in all_tasks
            if t.status_derived in (TaskState.VERIFIED, TaskState.SHIPPED)
        ),
    }
    counter_html = "".join(
        f'<div class="counter"><div class="n">{v}</div><div class="k">{esc(k)}</div></div>'
        for k, v in counters.items()
    )
    counter_html += (
        '<div class="counter"><div class="n">'
        f'{cell("unavailable — no agent telemetry in v1")}'
        '</div><div class="k">active agents</div></div>'
    )

    project_rows = []
    for p in factory.projects:
        agents = ", ".join(a.agent_id for a in p.agents) or "(none)"
        attention_count = sum(1 for t in p.tasks if t.status_derived in _ATTENTION)
        project_rows.append(
            [
                f'<a href="/p/{esc(p.project_id)}">{esc(p.project_id)}</a>',
                state_badge(p.status),
                cell(p.progress.text),
                esc(agents),
                str(len(p.tasks)),
                str(attention_count),
            ]
        )
    project_table = table(
        ["project", "status", "progress", "agents", "tasks", "attention"],
        project_rows,
    )

    ledger_rows = []
    for p in factory.projects:
        for t in p.tasks:
            ledger_rows.append(
                [
                    f'<a href="/p/{esc(p.project_id)}/t/{esc(t.task_id)}">{esc(t.task_id)}</a>',
                    esc(fmt(t.title)),
                    cell(t.status_claim),
                    state_badge(t.status_derived),
                    cell(t.verified_commit),
                    cell(t.last_activity),
                    "attention" if t.status_derived in _ATTENTION else "",
                ]
            )
    ledger_table = table(
        ["id", "title", "claim", "derived", "verified sha", "last activity", "attention"],
        ledger_rows,
    )

    next_notes = []
    for p in factory.projects:
        note = fmt(p.next_planned_note)
        if not note.startswith("unavailable"):
            next_notes.append(f"<li>{esc(p.project_id)}: {esc(note)}</li>")
    next_html = (
        f'<h2>Next planned</h2><ul>{"".join(next_notes)}</ul>' if next_notes else ""
    )

    body = f"""
<h1>Factory overview</h1>
<div class="counters">{counter_html}</div>

<h2>Projects</h2>
{project_table}

<h2>Task ledger — done / left</h2>
{ledger_table}

{next_html}
""".strip()

    return page(title=f"{factory.projects[0].project_id if factory.projects else 'factory'} — DARK FACTORY", factory=factory, body=body)
