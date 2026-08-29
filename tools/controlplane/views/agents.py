"""`/agents`, `/agents/{aid}` — design.md §14: identity and role only, every
telemetry field honestly `unavailable` (no live activity in v1)."""

from __future__ import annotations

from tools.controlplane.model import Factory
from tools.controlplane.views.common import cell, esc, fmt, page, table


def render_list(factory: Factory) -> str:
    rows = []
    for p in factory.projects:
        for a in p.agents:
            rows.append(
                [
                    f'<a href="/agents/{esc(a.agent_id)}">{esc(a.agent_id)}</a>',
                    esc(p.project_id),
                    esc(fmt(a.roles)),
                    esc(fmt(a.task_ids)),
                    cell(a.status),
                    cell(a.last_activity),
                ]
            )
    body = f"""
<h1>Agents</h1>
{table(["agent", "project", "roles", "tasks", "status", "last activity"], rows)}
""".strip()
    return page(title="agents — DARK FACTORY", factory=factory, body=body)


def render_detail(factory: Factory, agent_id: str) -> str:
    entries = [
        (p, a)
        for p in factory.projects
        for a in p.agents
        if a.agent_id == agent_id
    ]

    if not entries:
        body = f'<h1>{esc(agent_id)}</h1><p class="unavail">unavailable — no agent with this id appears in any project ledger</p>'
        return page(title=f"{agent_id} — DARK FACTORY", factory=factory, body=body)

    sections = []
    for p, a in entries:
        sections.append(
            f"""
<h2>{esc(p.project_id)}</h2>
<div class="box">
  <div>roles: {esc(fmt(a.roles))}</div>
  <div>tasks: {esc(fmt(a.task_ids))}</div>
  <div>model: {cell(a.model)}</div>
  <div>status: {cell(a.status)}</div>
  <div>current objective: {cell(a.current_objective)}</div>
  <div>current tool: {cell(a.current_tool)}</div>
  <div>current file: {cell(a.current_file)}</div>
  <div>parent agent: {cell(a.parent_agent)}</div>
  <div>started at: {cell(a.started_at)} — last activity: {cell(a.last_activity)}</div>
  <div>worktree: {cell(a.worktree)} — branch: {cell(a.branch)}</div>
</div>
""".strip()
        )

    body = f"""
<h1>{esc(agent_id)}</h1>
{''.join(sections)}
""".strip()
    return page(title=f"{agent_id} — DARK FACTORY", factory=factory, body=body)
