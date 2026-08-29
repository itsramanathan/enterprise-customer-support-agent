"""`/p/{pid}/evidence` — design.md §12: evidence explorer grouped by claim."""

from __future__ import annotations

from collections import defaultdict

from tools.controlplane.model import Factory, Project
from tools.controlplane.views.common import cell, esc, fmt, page, table


def render(factory: Factory, project: Project) -> str:
    by_task: dict[str, list] = defaultdict(list)
    for item in project.evidence:
        by_task[fmt(item.task_id)].append(item)

    sections = []
    for task_id in sorted(by_task):
        rows = [
            [
                esc(item.claim),
                esc(item.kind),
                esc(item.provenance.value),
                cell(item.disposition),
                cell(item.proof),
                esc(fmt(item.proof_exists)),
                cell(item.verified_sha),
                esc(item.source),
            ]
            for item in by_task[task_id]
        ]
        sections.append(
            f"<h3>{esc(task_id)}</h3>"
            + table(
                ["claim", "kind", "provenance", "disposition", "proof", "proof file exists", "verified sha", "source"],
                rows,
            )
        )

    body = f"""
<h1>{esc(project.project_id)} — evidence</h1>
{''.join(sections) or '<p class="unavail">unavailable — no risk.yaml evidence recorded in this project</p>'}
""".strip()

    return page(title=f"{project.project_id} evidence — DARK FACTORY", factory=factory, body=body)
