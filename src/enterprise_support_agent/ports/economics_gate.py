"""BudgetGate, SemanticCache ports — derived, no TS contract ever existed for
this module (BLUEPRINT.md §5). ADR 0019-0020."""
from __future__ import annotations

from typing import Protocol


class BudgetGate(Protocol):
    def reserve(self, tenant_id: str, estimated_tokens: int) -> bool: ...


class SemanticCache(Protocol):
    def get(self, cache_key: str) -> str | None: ...

    def put(self, cache_key: str, value: str) -> None: ...
