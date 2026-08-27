"""Fix 02 §2 — the declaration in `.harness/learned/repo-model/index.yaml`'s
`discovery_categories` block must match discovery reality at HEAD:
`present: true` implies discovery is non-empty; `present: false` implies
discovery is EMPTY. This is the mechanism that makes a future task (e.g.
TASK-0004 adding `ingestion_runner.py`) fail loudly the moment the code
lands: `background_jobs`'s case below starts failing until the declaration
is flipped, and flipping it is what obligates a covering invariant
(check.py's `discovery.uncovered_category`).
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.invariants._discovery import CANONICAL_CATEGORIES

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_declaration() -> dict[str, dict[str, object]]:
    index_path = REPO_ROOT / ".harness" / "learned" / "repo-model" / "index.yaml"
    data = yaml.safe_load(index_path.read_text(encoding="utf-8")) or {}
    return data.get("discovery_categories") or {}


@pytest.mark.parametrize("category", sorted(CANONICAL_CATEGORIES))
def test_declaration_matches_discovery_at_head(category: str) -> None:
    """structural-only: compares a hand-maintained YAML declaration against
    LIVE discovery functions run over the repo (`CANONICAL_CATEGORIES[...]
    (REPO_ROOT)`) — the discovery functions themselves are the check's
    subject, not a product-code entry point to call as "behaviour"; there
    is no `tools.harness.*`/`enterprise_support_agent.*` import for this
    guarantee to exercise. Enumerate-from-reality (this file's own
    pattern) already IS the closest thing to a runtime proof this class of
    guarantee can have. (fix 12b)"""
    declaration = _load_declaration()
    assert category in declaration, (
        f"{category!r} has no entry in .harness/learned/repo-model/index.yaml's "
        "discovery_categories block"
    )
    present = declaration[category].get("present")
    discovered = CANONICAL_CATEGORIES[category](REPO_ROOT)

    if present is True:
        assert discovered, f"{category}: declared present: true but discovery found nothing at HEAD"
    elif present is False:
        assert not discovered, (
            f"{category}: declared present: false but discovery found {discovered} at HEAD — "
            "flip the declaration and add a covering invariant"
        )
    else:
        pytest.fail(f"{category}: declaration's `present` must be true or false, got {present!r}")


def test_declaration_has_no_extra_or_missing_categories() -> None:
    """structural-only: set comparison between the declared category keys
    (YAML) and the canonical registered ones (a same-module dict) — a
    source/config-shape check, same reasoning as
    test_declaration_matches_discovery_at_head above."""
    declaration = _load_declaration()
    declared_keys = set(declaration)
    canonical_keys = set(CANONICAL_CATEGORIES)
    assert declared_keys == canonical_keys, (
        f"extra declared: {declared_keys - canonical_keys}, "
        f"missing declared: {canonical_keys - declared_keys}"
    )
