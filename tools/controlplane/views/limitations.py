"""`/limitations` — design.md §23: sanctioned-exceptions limitations plus the
control plane's own, static, always shown."""

from __future__ import annotations

from tools.controlplane.model import Factory
from tools.controlplane.views.common import cell, esc, page, table


def render(factory: Factory) -> str:
    sections = []
    for p in factory.projects:
        rows = [
            [
                esc(lim.id),
                esc(lim.title),
                esc(lim.source),
                cell(lim.disposition),
                cell(lim.owner),
                cell(lim.recorded_at),
            ]
            for lim in p.limitations
        ]
        sections.append(
            f"<h2>{esc(p.project_id)} — recorded limitations</h2>"
            + table(["id", "title", "source", "disposition", "owner", "recorded at"], rows)
        )

    cp_rows = [
        [esc(lim.id), esc(lim.title), esc(lim.source), esc(", ".join(lim.tags))]
        for lim in factory.limitations
    ]
    cp_table = table(["id", "title", "source", "tags"], cp_rows)

    body = f"""
<h1>Limitations</h1>
<h2>Control plane's own limitations (design.md §9)</h2>
{cp_table}
{''.join(sections)}
""".strip()
    return page(title="limitations — DARK FACTORY", factory=factory, body=body)
