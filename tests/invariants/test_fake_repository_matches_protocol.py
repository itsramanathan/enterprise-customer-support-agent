"""INV-API-0002's proof (harness batch unit P-M2, carry-forward 8a of
TASK-0016): the shared offline double `FakeKnowledgeRepository`
(tests/api/_knowledge_fake_repository.py) must agree with the
`WorkspaceAgentRepository` Protocol it stands in for.

Why this exists: every AST-walking invariant in this directory reads
`src/` only (`SRC_ROOT.rglob`), so a subtask that may not edit
`api/repository.py` and patches only the fake — or the reverse, a Protocol
method gaining a parameter nobody mirrors into the fake — drifts with no
suite noticing. It happened twice in TASK-0016 (the enable-shape probe;
the 0011 pairing CHECK mirrored into the fake only by a reviewer's
diligence), and at this unit's base sha `mark_job_failed` had already lost
`extra_audit_events` (TASK-0012 §13.4) on the fake side.

The rule, checked with `inspect` over the imported classes (never by
naming methods by hand):

  * the fake's public (non-`_`) method names are EXACTLY the Protocol's;
  * each shared method has the same parameters, in order, with the same
    name, kind (positional / keyword-only / ...) and has-a-default flag;
  * each shared method has the same async-ness.

Annotations and default VALUES are deliberately not compared — most fake
methods are unannotated, and the Protocol is the only place a default's
value is authoritative. Extra helpers on the fake are allowed only when
`_`-prefixed (its existing convention: `_get`, `_audit`, `_row`, ...), so a
fake-only method can never read as repository surface to a route test.

The behavioural sibling (`test_checker_reports_a_patched_protocol_method`)
proves the checker is not vacuous: a copy of the Protocol with ONE method's
signature altered is reported, and reported by name.
"""
from __future__ import annotations

import inspect
from typing import Protocol

from enterprise_support_agent.api.repository import WorkspaceAgentRepository

from tests.api._knowledge_fake_repository import FakeKnowledgeRepository


def _public_methods(cls: type) -> dict[str, object]:
    """MRO-inclusive (so a Protocol subclass used as a probe still carries
    its inherited surface); `typing.Protocol`/`Generic` contribute no
    public functions of their own.

    The flip side of MRO-inclusiveness is that a DOUBLE which inherits from
    the Protocol would carry every port method as an inherited `...` stub
    and compare equal with any number of methods deleted — that case is
    refused up front in `signature_disagreements`, not papered over here
    with `vars()` (which would break the Protocol-subclass probes)."""
    return {name: fn for name, fn in inspect.getmembers(cls, inspect.isfunction) if not name.startswith("_")}


def _shape(fn: object) -> list[tuple[str, str, bool]]:
    return [
        (p.name, p.kind.name, p.default is not inspect.Parameter.empty)
        for p in inspect.signature(fn).parameters.values()  # type: ignore[arg-type]
    ]


def signature_disagreements(protocol_cls: type, fake_cls: type) -> list[str]:
    """Every way `fake_cls`'s public surface differs from `protocol_cls`'s,
    one human-readable line each; empty means the two agree.

    A `fake_cls` that inherits from `protocol_cls` is reported as a single
    disagreement and nothing else is compared: inheritance makes the proof
    vacuous (every missing method is satisfied by the inherited `...` stub,
    which returns `None` to a route test). Protocol subclasses are exempt —
    they are specification probes (`class _Patched(Port, Protocol)`), not
    doubles; a double declared with a `Protocol` base would slip through,
    which is absurd enough to leave undefended. (A protocol class must name
    `Protocol` directly in its bases — that is the check, rather than
    `typing.is_protocol`, which is 3.13+ while the package floor is 3.11.)"""
    if protocol_cls in fake_cls.__mro__ and Protocol not in fake_cls.__bases__:
        return [
            f"{fake_cls.__name__} inherits from {protocol_cls.__name__}: every Protocol method is satisfied by an "
            "inherited `...` stub, so the comparison is vacuous — declare the double as a plain class"
        ]
    protocol = _public_methods(protocol_cls)
    fake = _public_methods(fake_cls)
    out: list[str] = []
    for name in sorted(set(protocol) - set(fake)):
        out.append(f"{name}: on the Protocol but missing from the fake")
    for name in sorted(set(fake) - set(protocol)):
        out.append(f"{name}: public on the fake but not a Protocol method (prefix with `_` if it is a helper)")
    for name in sorted(set(protocol) & set(fake)):
        p_fn, f_fn = protocol[name], fake[name]
        p_async, f_async = inspect.iscoroutinefunction(p_fn), inspect.iscoroutinefunction(f_fn)
        if p_async != f_async:
            out.append(f"{name}: Protocol async={p_async}, fake async={f_async}")
        p_shape, f_shape = _shape(p_fn), _shape(f_fn)
        if p_shape != f_shape:
            out.append(f"{name}: Protocol parameters {p_shape} != fake parameters {f_shape}")
    return out


def test_protocol_is_non_vacuous() -> None:
    """Sanity floor: the Protocol actually has a public surface to compare
    against, and it is entirely coroutine methods — the property that
    lets a sync `_`-prefixed helper on the fake never shadow a port method."""
    methods = _public_methods(WorkspaceAgentRepository)
    assert len(methods) > 10, f"WorkspaceAgentRepository exposes only {sorted(methods)}"
    assert all(inspect.iscoroutinefunction(fn) for fn in methods.values())


def test_fake_repository_matches_protocol() -> None:
    disagreements = signature_disagreements(WorkspaceAgentRepository, FakeKnowledgeRepository)
    assert disagreements == [], (
        "FakeKnowledgeRepository has drifted from WorkspaceAgentRepository (carry-forward 8a):\n  "
        + "\n  ".join(disagreements)
    )


def test_checker_reports_a_patched_protocol_method() -> None:
    """Behavioural sibling: mutate ONE method's signature on a copy of the
    Protocol and the checker must report exactly that method — by name,
    with the parameter shapes — and nothing else. A checker that compared
    only names, or only counts, or only the fake's own `vars()`, would
    either miss this or drown it in 60 false extras."""
    picked = "mark_job_failed"
    original = _public_methods(WorkspaceAgentRepository)[picked]
    original_shape = _shape(original)

    class _Patched(WorkspaceAgentRepository, Protocol):
        async def mark_job_failed(self, job_id, *, error, an_extra_kw_only_param) -> bool:  # type: ignore[override]
            ...

    patched_shape = _shape(_public_methods(_Patched)[picked])
    assert patched_shape != original_shape  # the mutation is real

    # Protocol-copy vs. the real Protocol: only the patched method differs.
    reported = signature_disagreements(_Patched, WorkspaceAgentRepository)
    assert len(reported) == 1, reported
    assert reported[0].startswith(f"{picked}: Protocol parameters ")
    assert str(original_shape) in reported[0]

    # And async-ness drift is its own line: a sync re-declaration is caught
    # even when the parameters match exactly.
    class _SyncPatched(WorkspaceAgentRepository, Protocol):
        def mark_job_failed(  # type: ignore[override]
            self, job_id, *, error, failure_kind, actor_user_id, request_id, lease_owner, extra_audit_events=None
        ) -> bool:
            ...

    reported = signature_disagreements(WorkspaceAgentRepository, _SyncPatched)
    assert reported == [f"{picked}: Protocol async=True, fake async=False"], reported


def test_checker_reports_missing_and_extra_public_methods() -> None:
    """Behavioural sibling for the name-set half: a double missing a
    Protocol method AND carrying a public non-Protocol helper is reported
    on both counts; the same helper `_`-prefixed is not."""

    class _Bare:
        async def get_agent(self, workspace_id, agent_id):
            ...

        async def helper_that_should_be_private(self):
            ...

        async def _fine(self):
            ...

    class _Port(Protocol):
        async def get_agent(self, workspace_id, agent_id) -> object: ...
        async def get_membership(self, workspace_id, user_id) -> object: ...

    reported = signature_disagreements(_Port, _Bare)
    assert reported == [
        "get_membership: on the Protocol but missing from the fake",
        "helper_that_should_be_private: public on the fake but not a Protocol method "
        "(prefix with `_` if it is a helper)",
    ], reported


def test_checker_reports_a_fake_that_inherits_the_protocol() -> None:
    """Behavioural sibling for the fail-open the reviewer found: a double
    declared `class Fake(WorkspaceAgentRepository)` inherits every Protocol
    method as a `...` stub, so an MRO-inclusive comparison reports NOTHING no
    matter how many methods the double deletes — route tests would then get
    `None` from the stub, exactly the drift this proof exists to catch. The
    checker must report the inheritance itself, by name, as the single
    disagreement, rather than a vacuous empty list."""

    class _Inherit(WorkspaceAgentRepository):  # a plain subclass, not a Protocol probe
        pass

    reported = signature_disagreements(WorkspaceAgentRepository, _Inherit)
    assert len(reported) == 1, reported
    assert reported[0].startswith("_Inherit inherits from WorkspaceAgentRepository"), reported
    assert "vacuous" in reported[0], reported
