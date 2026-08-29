"""Static proof of contracts §13.2/§13.8's "content written once" claim
(TASK-0012 group (e)): "This is the only `UPDATE` of `knowledge_source_
versions.content` anywhere under `src/`; a static invariant pins it" /
"`record_parse_result` is the only `content` UPDATE site and is
CAS-shaped (static)". AST/regex over source text, never a runtime call —
the LIVE half (a real re-claim converges, a second claimant's write is
rejected) is `tests/api/test_ingestion_worker.py` under `@pytest.mark.infra`.

Two properties:

1. Exactly one function under `src/` contains a string literal that sets
   `knowledge_source_versions.content` via `UPDATE ... SET content = ...`
   (the `_sha256`-suffixed column name is excluded by the regex requiring
   `content` to be followed directly by `=`, not `_sha256 =`) — and that
   function is `record_parse_result` on `AsyncpgWorkspaceAgentRepository`
   in `api/repository.py`. `INSERT INTO knowledge_source_versions` sites
   (row creation, not this claim) are excluded by construction: the regex
   only matches `UPDATE`.
2. That literal's `WHERE` clause carries every clause contracts §13.2
   specifies: `content = ''`, `status = 'staged'`, `blob_id IS NOT NULL`,
   and the lease-guard `EXISTS (... lease_owner ... status = 'running')`.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from ._discovery import _iter_source_files

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "enterprise_support_agent"

_EXPECTED_FILE = "api/repository.py"  # relative to SRC_ROOT
_EXPECTED_FUNCTION = "record_parse_result"

# Matches `UPDATE knowledge_source_versions ... SET ... content =` but NOT
# `... content_sha256 =` — `content` must be followed (after optional
# whitespace) directly by `=`, which fails to match when `_sha256` sits
# between the two.
_CONTENT_UPDATE_RE = re.compile(
    r"UPDATE\s+knowledge_source_versions\b.*\bSET\b.*\bcontent\s*=",
    re.IGNORECASE | re.DOTALL,
)


def _string_literals(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _content_update_sites(root: Path) -> dict[str, list[str]]:
    """path (relative to `root`) -> [qualified function names] whose body
    contains a string literal matching `_CONTENT_UPDATE_RE`. Relative to
    `root` itself (not a fixed repo-wide base) so this works identically
    whether `root` is the real `SRC_ROOT` or a synthetic `tmp_path` tree
    the negative fixture below builds."""
    sites: dict[str, list[str]] = {}
    for path in _iter_source_files(root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            literals = _string_literals(node)
            if any(_CONTENT_UPDATE_RE.search(lit) for lit in literals):
                rel = str(path.relative_to(root))
                sites.setdefault(rel, []).append(node.name)
    return sites


def test_content_update_sites_are_discovered_and_non_empty() -> None:
    """structural-only: non-vacuity guard (EXP-0006) — if this ever finds
    NOTHING, the "exactly one site" proof below would vacuously pass on a
    codebase that deleted `record_parse_result` entirely."""
    sites = _content_update_sites(SRC_ROOT)
    assert sites, "no `UPDATE knowledge_source_versions SET ... content = ...` literal found under src/"


def test_exactly_one_content_update_site_and_it_is_the_cas() -> None:
    """structural-only: AST scan over ALL of `src/`, same class as every
    other static invariant here. Contracts §13.2/§13.8: `content` is
    written by exactly one UPDATE site, `record_parse_result`, and its
    WHERE clause carries the full CAS/lease guard."""
    sites = _content_update_sites(SRC_ROOT)
    total = sum(len(fns) for fns in sites.values())
    assert total == 1, (
        f"expected exactly one UPDATE-content site under src/, found {total}: {sites}"
    )
    assert sites == {_EXPECTED_FILE: [_EXPECTED_FUNCTION]}, (
        f"the one UPDATE-content site must be {_EXPECTED_FUNCTION} in {_EXPECTED_FILE}, found: {sites}"
    )

    # `api/repository.py` declares `record_parse_result` TWICE: once as a
    # `...`-bodied stub on the `WorkspaceAgentRepository` Protocol, once
    # as the real implementation on `AsyncpgWorkspaceAgentRepository`. An
    # `ast.walk`-order `next(...)` would find the Protocol stub first (it
    # is declared earlier in the file) and its body has no string
    # literals at all — so the concrete class must be named explicitly.
    tree = ast.parse((SRC_ROOT / _EXPECTED_FILE).read_text(encoding="utf-8"))
    impl_class = next(
        n
        for n in tree.body
        if isinstance(n, ast.ClassDef) and n.name == "AsyncpgWorkspaceAgentRepository"
    )
    func = next(
        n
        for n in impl_class.body
        if isinstance(n, ast.AsyncFunctionDef) and n.name == _EXPECTED_FUNCTION
    )
    literals = _string_literals(func)
    update_literal = next(lit for lit in literals if _CONTENT_UPDATE_RE.search(lit))

    for required in ("content = ''", "status = 'staged'", "blob_id IS NOT NULL"):
        assert required in update_literal, (
            f"{_EXPECTED_FUNCTION}'s content UPDATE is missing required WHERE clause {required!r}"
        )
    assert "lease_owner" in update_literal and "'running'" in update_literal, (
        f"{_EXPECTED_FUNCTION}'s content UPDATE is missing the lease-guard EXISTS clause"
    )


def test_negative_fixture_with_a_second_update_site_is_detected(tmp_path: Path) -> None:
    """structural-only: RED-case fixture (EXP-0006) — a synthetic module
    under `tmp_path`, never the real source tree, proving the scan
    actually flags a second content-write site rather than passing on
    any input."""
    fixture_root = tmp_path / "src"
    scoped_dir = fixture_root / "adapters" / "knowledge"
    scoped_dir.mkdir(parents=True)
    (fixture_root / "api").mkdir(parents=True)

    real_shaped = fixture_root / "api" / "repository.py"
    real_shaped.write_text(
        "class AsyncpgWorkspaceAgentRepository:\n"
        "    async def record_parse_result(self, connection):\n"
        "        await connection.execute(\n"
        "            \"UPDATE knowledge_source_versions SET content = $1 WHERE id = $2 "
        "AND content = '' AND status = 'staged' AND blob_id IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM ingestion_jobs WHERE lease_owner = $3 AND status = 'running')\"\n"
        "        )\n"
    )
    rogue = scoped_dir / "rogue_backfill.py"
    rogue.write_text(
        "async def backfill_content(connection):\n"
        "    await connection.execute(\n"
        "        \"UPDATE knowledge_source_versions SET content = $1 WHERE id = $2\"\n"
        "    )\n"
    )

    sites = _content_update_sites(fixture_root)
    total = sum(len(fns) for fns in sites.values())
    assert total == 2, f"fixture must actually contain two content-update sites for this test to mean anything: {sites}"
    assert total != 1
