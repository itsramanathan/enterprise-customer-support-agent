"""Fix 01b — FORBIDDEN_PROBE_PATHS was enumerable-only, so a broad pattern
that happened to avoid every probe passed unforbidden. Found in review of
fix 01 (docs/harness-fixes/01-attestation-freshness.md): `^docs/.*` and
`.*\\.md$` both returned `None` from `_pattern_matches_forbidden_probe`,
which would let commits to docs/specs/*.md (frozen contracts), CLAUDE.md,
README.md, or IMPLEMENTATION_LOOP.md look like attestation-only if someone
declared either pattern in `.harness/attestation-paths.yaml`. Same class of
gap: learned records, kickoff.yaml, and build/infra config were never
probed at all.

This file adds the missing probes (real, non-attestation paths) and locks
in that the broad patterns a forger would reach for are refused.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tools.harness import _gate_provenance as gp

# Real repo paths that change what a gate's evidence is actually about —
# a frozen spec, a learned record retrieval depends on, project/build
# config, or CI — none of them attestation. Each must be enough, on its
# own, to forbid a pattern scoped exactly to it.
NEW_FORBIDDEN_PROBE_PATHS: tuple[str, ...] = (
    "docs/specs/x.md",
    "CLAUDE.md",
    "README.md",
    "IMPLEMENTATION_LOOP.md",
    ".harness/learned/invariants/INV-0001.yaml",
    ".harness/learned/skills/x.md",
    ".harness/learned/repo-model/index.yaml",
    ".harness/kickoff.yaml",
    "pyproject.toml",
    "alembic.ini",
    "docker-compose.yml",
    "Dockerfile",
    "frontend/package.json",
    "frontend/next.config.js",
    "e2e/playwright.config.ts",
    "e2e/fixtures.ts",
    ".env.example",
    ".github/workflows/ci.yml",
)


@pytest.mark.parametrize("path", NEW_FORBIDDEN_PROBE_PATHS)
def test_new_probe_path_forbids_a_pattern_scoped_exactly_to_it(path: str) -> None:
    """A pattern anchored to exactly this one path (nonsensical as a real
    allowlist entry, but the narrowest possible probe of coverage) must be
    refused — i.e. `path` must be present in FORBIDDEN_PROBE_PATHS. RED:
    none of these paths are probed today, so this pattern is wrongly
    accepted (returns None)."""
    compiled = re.compile("^" + re.escape(path) + "$")
    probe = gp._pattern_matches_forbidden_probe(compiled)
    assert probe == path, (
        f"{path!r} is not in FORBIDDEN_PROBE_PATHS — a pattern scoped exactly to it "
        "was wrongly accepted as attestation-only"
    )


# Broad patterns a forger (or an overly generous allowlist author) would
# actually reach for. `^\.harness/.*` is deliberately excluded here: it
# already matches the pre-existing `.harness/tasks/SCHEMA.yaml` probe and
# was never the gap — the gap was docs/, bare-filename, and config-ish
# patterns matching *nothing*.
BROAD_FORBIDDEN_PATTERNS: tuple[str, ...] = (
    "^docs/.*",
    r".*\.md$",
    "^[^/]+$",
    ".*config.*",
)


@pytest.mark.parametrize("pattern_str", BROAD_FORBIDDEN_PATTERNS)
def test_broad_pattern_is_recognized_as_forbidden(pattern_str: str) -> None:
    """RED: with the old FORBIDDEN_PROBE_PATHS these patterns matched no
    probe at all and were silently accepted into the effective allowlist."""
    compiled = re.compile(pattern_str)
    probe = gp._pattern_matches_forbidden_probe(compiled)
    assert probe is not None, f"{pattern_str!r} matched no forbidden probe path"


def test_harness_prefix_pattern_remains_forbidden() -> None:
    """Regression guard, not a RED case (this already held before fix 01b):
    `^\\.harness/.*` must stay forbidden now that more `.harness/` paths are
    probed, not just SCHEMA.yaml."""
    compiled = re.compile(r"^\.harness/.*")
    assert gp._pattern_matches_forbidden_probe(compiled) is not None


def test_docs_harness_pattern_stays_accepted_and_does_not_match_specs() -> None:
    """Regression guard, not a RED case (true by construction of the regex
    both before and after this fix): the real allowlist's own
    `^docs/harness-[^/]+\\.md$` pattern (defects/design/assessment docs) must
    remain ACCEPTED — narrower than the forbidden `^docs/.*` — and must not
    match `docs/specs/x.md`, a frozen contract, not an assessment."""
    compiled = re.compile(r"^docs/harness-[^/]+\.md$")
    assert gp._pattern_matches_forbidden_probe(compiled) is None
    assert compiled.match("docs/specs/x.md") is None


def test_real_allowlist_patterns_still_never_match_any_forbidden_probe() -> None:
    """Same property as test_attestation_freshness.py's real-allowlist test,
    re-checked here after the probe list grows: a probe addition must not
    accidentally forbid a pattern the real `.harness/attestation-paths.yaml`
    already relies on."""
    repo_root = Path(__file__).resolve().parents[2]
    result = gp.load_attestation_allowlist(repo_root)
    assert result.loadable is True, result.error
    assert result.forbidden == (), result.forbidden
