"""`/memory` — design.md §27: `.harness/learned/experiences/` (EXP records)
shown as advisory patterns; `seen_count` is `unavailable` (v1 has no read
telemetry on these records)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.controlplane import ledger as ledger_mod
from tools.controlplane.model import Factory
from tools.controlplane.views.common import cell, esc, page, table


def _load_experiences(harness_dir: Path) -> tuple[dict[str, Any], ...]:
    return ledger_mod.load_project_ledger(harness_dir).experiences


def render(factory: Factory, config: ledger_mod.FactoryConfig) -> str:
    sections = []
    for pc in config.projects:
        records = _load_experiences(pc.harness_dir)
        rows = []
        for rec in sorted(records, key=lambda r: str(r.get("id", ""))):
            raw_scope = rec.get("scope")
            scope: dict[str, Any] = raw_scope if isinstance(raw_scope, dict) else {}
            rows.append(
                [
                    esc(rec.get("id", "?")),
                    esc(scope.get("area", "unavailable")),
                    esc((rec.get("correct_rule") or "")[:200]),
                    "unavailable — no read telemetry recorded on this record",
                ]
            )
        sections.append(
            f"<h2>{esc(pc.project_id)} ({len(records)} record(s))</h2>"
            + table(["id", "area", "correct rule (advisory)", "seen count"], rows)
        )

    body = f"""
<h1>Memory</h1>
<p>Advisory patterns from `.harness/learned/experiences/` — these are lessons the harness has
recorded, not enforced rules; the control plane does not check whether an implementer followed
one.</p>
{''.join(sections)}
""".strip()
    return page(title="memory — DARK FACTORY", factory=factory, body=body)
