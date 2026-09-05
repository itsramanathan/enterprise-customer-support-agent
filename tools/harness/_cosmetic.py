"""fix16 §3 `tier: cosmetic` — behaviour-preserving diff classifier.

RED stub: signatures only. Every verdict is the fail-OPEN placeholder so
the fail-closed rows in tests/harness/test_cosmetic.py fail on their own
assertion rather than on ImportError.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Token:
    kind: str  # code | string | template | jsx_text | comment
    value: str


def tokenize(source: str, *, jsx: bool) -> list[Token]:
    return []


@dataclass(frozen=True)
class CosmeticVerdict:
    path: str
    ok: bool
    reason: str
    first_difference: str | None = None


def classify(path: str, before: bytes | None, after: bytes | None) -> CosmeticVerdict:
    return CosmeticVerdict(path, True, "stub", None)


def classify_diff(repo_root: Path, base_sha: str, head_sha: str) -> list[CosmeticVerdict]:
    return []
