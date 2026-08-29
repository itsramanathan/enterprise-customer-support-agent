"""`/invariants` — design.md §21: `.harness/learned/invariants/` INV records,
with an `enforced_by` column drawn from the record itself (its `proof.path`
and `proof.command`) — the control plane does not maintain a second,
hand-authored taxonomy of what those records already state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.controlplane import ledger as ledger_mod
from tools.controlplane.model import Factory
from tools.controlplane.views.common import cell, esc, page, table


def _load_invariants(harness_dir: Path) -> tuple[dict[str, Any], ...]:
    return ledger_mod.load_project_ledger(harness_dir).invariants


def render(factory: Factory, config: ledger_mod.FactoryConfig) -> str:
    sections = []
    for pc in config.projects:
        records = _load_invariants(pc.harness_dir)
        rows = []
        for rec in sorted(records, key=lambda r: str(r.get("id", ""))):
            raw_proof = rec.get("proof")
            proof: dict[str, Any] = raw_proof if isinstance(raw_proof, dict) else {}
            enforced_by = proof.get("command") or proof.get("path") or "not enforced"
            rows.append(
                [
                    esc(rec.get("id", "?")),
                    esc(rec.get("state", "unavailable")),
                    esc(rec.get("proof_status", "unavailable")),
                    esc(rec.get("severity", "unavailable")),
                    esc(str(proof.get("path", "unavailable"))),
                    esc(str(enforced_by)),
                    esc(rec.get("last_verified", "unavailable")),
                ]
            )
        sections.append(
            f"<h2>{esc(pc.project_id)} ({len(records)} record(s))</h2>"
            + table(["id", "state", "proof status", "severity", "proof path", "enforced by", "last verified"], rows)
        )

    body = f"""
<h1>Invariants</h1>
<p class="unavail">this lists the `.harness/learned/invariants/` records this project's ledger actually
contains; the design's own control-plane universal invariant list (INV-001..012) is not
reproduced here to avoid inventing a second taxonomy the ledger does not carry.</p>
{''.join(sections)}
""".strip()

    return page(title="invariants — DARK FACTORY", factory=factory, body=body)
