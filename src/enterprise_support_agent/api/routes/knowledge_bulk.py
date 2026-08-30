"""TASK-0016 (`docs/specs/phase2-contracts.md` §16.4/§16.5, plan §8.2) — the
two corpus-management verbs the knowledge slice has never had:

    POST /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sources/{sid}/enable
    POST /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sources:bulk

**Why a separate module from `routes/knowledge.py`.** The URL paths are
§8.2's and are unchanged; only the Python module differs. `routes/
knowledge.py` is a 1100-line file owned by a concurrent workstream, and two
agents opening it at once is EXP-0004's recorded failure. TASK-0015 split
`POST .../knowledge/sync` out into `knowledge_sync.py` for exactly this
reason; this module copies that shape, including the full router prefix and
the mount point (see below).

**Re-enable had to ship with bulk, not after it.** Until now disable was a
one-way door — `DELETE .../sources/{sid}` sets `disabled_at` and there was no
verb that cleared it — so offering "disable forty sources at once" would have
been offering an irreversible mass action. Enable is the precondition for
bulk disable, which is why the two are one unit of work.

**Enable does not restore the serving pointer, and that is the single most
important line in this file.** `disable_source` tombstones by writing
`disabled_at` and does not touch `active_version_id` at all
(`api/repository.py`'s UPDATE sets `disabled_at` and `updated_at`, nothing
else — verified, not assumed), so a disabled
source's old pointer is still sitting in the column when enable runs.
"Helpfully" re-pointing it would take a source nobody re-approved and put it
straight back into the answering set. §16.4 states the rule as *leaves
`active_version_id` alone*; the source comes back needing to be trained
again, and §16.6 requires the UI to say so durably. This repository has
shipped the serving-pointer class of defect once already (EXP-0002, over 249
green backend tests; EXP-0010 names it).

**The per-id result IS the error channel for bulk.** A collection operation
must not have a scalar outcome, and each natural collapse loses something the
caller needed: a whole-call `404` over one stale id destroys the other
ninety-nine results; a whole-call `409` because one of forty sources was busy
discards every other outcome. So every id gets its own row. The one boundary
that stays a whole-call fact is tenancy — a non-member gets the `404`,
because handing them a result list would confirm which of the ids they
guessed exist.

**A per-id miss never says WHY it missed.** An id belonging to another agent
and an id that names nothing produce the identical row, with no `reason` on
either. Any difference — a distinct status, a `reason` present on one and
absent on the other — would let a caller enumerate another tenant's source
ids by diffing responses, however carefully the body were worded (I2).

**Enqueue-only.** The `train` action inserts `queued` rows through the same
`create_ingestion_job` the single-source train route calls, and returns. It
constructs no runner and imports no stage code — deliberately NOT reusing
that route's handler body, which under the `inline` execution mode hosts the
whole pipeline in-request. A hundred-source bulk train executed inline is a
request that never returns. `tests/invariants/
test_knowledge_api_never_executes_jobs.py` (INV-KNOW-0004) is the static
enforcer.

**Idempotency is structural, not checked here.** `0008`'s partial unique
index `ux_ingestion_jobs_one_open_per_source` is what makes bulk train, single
train, TASK-0015's agent-wide sync and the nightly due-set sweep safe against
each other: exactly one enqueue wins and the losers are *reported*
(`skipped`) rather than raised. This module does not perform a
check-then-insert of its own.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from enterprise_support_agent.api.config import Settings, get_request_settings
from enterprise_support_agent.api.errors import NotFoundError
from enterprise_support_agent.api.repository import (
    IngestionJobConflictError,
    MembershipRow,
    SourceAlreadyDisabledError,
    SourceDisabledError,
    SourceNotFoundError,
    WorkspaceAgentRepository,
)
from enterprise_support_agent.api.request_context import get_request_id
from enterprise_support_agent.api.routes.knowledge import _serialize_source
from enterprise_support_agent.api.routes.v1 import _require_agent
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy as get_repository
from enterprise_support_agent.api.tenancy import require_membership

# The FULL prefix, spelled exactly as `routes/knowledge.py` and
# `routes/knowledge_sync.py` spell it, because this router is mounted on the
# app in `api/main.py` rather than into another router. `knowledge_sync.py`
# records why that matters: mounted into `routes/v1.py`'s router with only
# the tail as its prefix, requests to the real URL are served correctly —
# the parent applies `/api/v1` on the way through — but the `APIRoute`
# objects the invariant suite enumerates carry a prefix-less path no client
# ever calls, so the repo's route inventory names a URL that does not exist.
# Every client-driven test passes throughout. Same prefix, one mount point,
# no discrepancy.
router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/agents/{agent_id}/knowledge")

# §16.5. Bounded because an unbounded collection verb is an unbounded amount
# of work per request; 100 is the plan's number and the UI's page size. The
# bound is INCLUSIVE at both ends — a request for exactly 100 is legal, and
# an off-by-one that refused a full page would make the UI's own maximum
# selection unusable.
_BULK_MIN_IDS = 1
_BULK_MAX_IDS = 100

# The three per-id outcomes that mean "nothing was done, here is why", with
# the reason text spelled once. `not_found` is deliberately absent: it
# carries NO reason, because a reason is where an enumeration oracle would
# hide (see this module's docstring).
_SKIPPED_ALREADY_DISABLED = "This source is already disabled."
_SKIPPED_DISABLED = "A disabled source cannot be trained."
_SKIPPED_BUSY = "A training job is already queued or running for this source."


def _clock(request: Request) -> datetime:
    """This app's ONE clock, read defensively.

    `create_app(..., now=None)` is the production default and stores `None`
    on `app.state.now` (`api/main.py`) — "real wall clock", resolved by each
    consumer. `api/tenancy.py` passes the `None` straight through to
    `auth.verify_session`, which handles it. Nothing here can pass `None`
    onward, so this resolves it: calling `app.state.now()` unconditionally
    would be a `TypeError` in every real deployment and in no test, since
    every test in `tests/api/` pins the clock."""
    now = request.app.state.now
    return datetime.now(timezone.utc) if now is None else now()


class EnableSourceBody(BaseModel):
    """§16.4's typed body. `reason` mirrors `DisableSourceBody`'s field —
    the two verbs are a pair and an operator's note belongs on both halves of
    it. Typed rather than absent so this mutating route satisfies the
    repo-wide typed-body rule (`tests/invariants/
    test_mutating_routes_typed_body.py`)."""

    reason: str | None = None


class BulkSourcesBody(BaseModel):
    """§16.5's typed body.

    `action` is a `Literal`, not an `enum.Enum`: the repo-wide rule is
    string-constant namespaces under `src/` (`ports/malware_scanner.py`'s
    `ScanStatus` is the template), and the `status_enums` invariant category
    flags a new `Enum`. A closed vocabulary is still a closed vocabulary —
    an unrecognised action is a `422`, never a silently ignored one.

    `ids` carries its bounds on the field so the refusal is FastAPI's own
    `422` at `("body","ids")`, before the handler runs. Refused, never
    truncated: a bulk call that silently processed the first hundred of a
    hundred-and-one would return `200` and report success over an item it
    never touched, which is strictly worse than an error — the operator
    believes the other one did something."""

    ids: list[uuid.UUID] = Field(min_length=_BULK_MIN_IDS, max_length=_BULK_MAX_IDS)
    action: Literal["train", "disable", "enable"]
    reason: str | None = None


def _result(
    source_id: uuid.UUID,
    status: str,
    *,
    job_id: uuid.UUID | None = None,
    reason: str | None = None,
) -> dict[str, object]:
    """One result row. `job_id` and `reason` are OMITTED rather than sent as
    `null` when they do not apply — §16.5 spells them as optional keys, and
    absence is unambiguous where a `null` invites a client to render an empty
    field."""
    row: dict[str, object] = {"id": str(source_id), "status": status}
    if job_id is not None:
        row["job_id"] = str(job_id)
    if reason is not None:
        row["reason"] = reason
    return row


@router.post("/sources/{source_id}/enable")
async def enable_source(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    request: Request,
    body: EnableSourceBody = EnableSourceBody(),
    membership: MembershipRow = Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
) -> dict[str, object]:
    """§16.4. **editor+** — the same floor as create, edit and disable. The
    agent-wide sync route next door is the admin+ one; copying it here would
    lock out the editor who is this route's primary caller.

    `_require_agent` first, so an agent in another workspace and an agent
    that does not exist produce the identical `404` every other route here
    produces (`tests/invariants/test_route_indistinguishability.py`).

    **Idempotent by contract.** Enabling an already-enabled source is a no-op
    that still returns the row and still audits. A second call must not
    `409` — a retry after a dropped response would look like a failure — and
    must not succeed silently without auditing, which would lose the record
    that someone acted, precisely in the case where they acted twice. Both
    halves live in `repository.enable_source`, in one transaction with its
    `knowledge_source.enable` audit write; this handler adds no
    check-then-act of its own, which is what would reintroduce the `409`.

    **What this route does NOT do:** touch `active_version_id`. See the
    module docstring."""
    await _require_agent(repository, workspace_id, agent_id)
    try:
        row = await repository.enable_source(
            workspace_id,
            agent_id,
            source_id,
            actor_user_id=membership.user_id,
            reason=body.reason,
            request_id=get_request_id(),
            # `app.state.now` is this app's ONE clock (api/main.py) — the
            # same callable session verification reads, so the two can never
            # drift apart. See `_clock` for why it is not called directly.
            now=_clock(request),
        )
    except SourceNotFoundError as exc:
        raise NotFoundError(f"Knowledge source {source_id} was not found.") from exc
    if row is None:
        raise NotFoundError(f"Knowledge source {source_id} was not found.")
    return {"source": _serialize_source(row)}


@router.post("/sources:bulk")
async def bulk_sources(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    request: Request,
    body: BulkSourcesBody,
    membership: MembershipRow = Depends(require_membership("editor")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
) -> dict[str, list[dict[str, object]]]:
    """§16.5. **editor+**, audited per affected source, `200` with a per-id
    result list.

    Bulk opens no lower-privilege path to a state single-source disable does
    not already reach at editor+ — what it adds is CARDINALITY, which is why
    §16.6 puts a typed count confirmation in front of bulk disable in the UI.
    That confirmation is a usability guard and explicitly NOT a security
    control: this endpoint is reachable directly, which is why every rule
    below is enforced and proven server-side.

    **Dedupe keeps the FIRST occurrence's position**, and the response is one
    row per DISTINCT id in request order. `dict.fromkeys` is the whole
    mechanism — a set would return rows in hash order, which no test that
    only checked the length would notice, and would leave a caller zipping
    request to response by index silently wrong. A duplicated id producing
    two rows would double-apply the action and double-count it in the
    confirmation the operator just typed.

    **Every id is applied and reported on its own.** There is no shared
    transaction across ids and no early return: an implementation that raised
    on the first miss and unwound would let one stale id — the ordinary
    outcome of acting on a list the operator loaded a minute ago — destroy
    ninety-nine good results. The consequence worth stating: a caller whose
    connection drops mid-call does not learn which ids were applied, and the
    mitigation is that every action here is idempotent per id, so the whole
    call is safe to retry.

    **The three repository calls are made HERE, in the handler body, rather
    than delegated to per-action helpers.** That is not a style choice.
    `tests/invariants/test_mutating_routes_audited.py` proves a route is
    audited by AST-walking the ENDPOINT for `repository.<method>(...)` calls
    and checking whether those methods write an audit event — one hop, by
    design, so that "provably audited" never blurs into "presumed audited".
    A dispatch through helper functions is invisible to that walk: this route
    failed the invariant with *"none of its repository calls (none) write an
    audit event"* while auditing perfectly well. The fix is to put the calls
    where the proof can see them, never to add this route to
    `_KNOWN_UNAUDITED_BY_DESIGN` — both of these routes are audited by
    design, and an entry there would be a claim that they are not."""
    await _require_agent(repository, workspace_id, agent_id)

    request_id = get_request_id()
    now = _clock(request)
    results: list[dict[str, object]] = []

    for source_id in dict.fromkeys(body.ids):
        if body.action == "train":
            # The three exceptions `create_ingestion_job` raises are the
            # single-source route's three status codes, re-expressed as
            # per-id rows. A `409` for a busy or disabled source is right
            # when the caller named ONE source and wrong when they named
            # forty — the code would be the only thing they got back.
            #
            # Nothing here constructs a runner. The single-source route
            # does, under the `inline` execution mode; this one does not,
            # in any mode (INV-KNOW-0004).
            try:
                job = await repository.create_ingestion_job(
                    workspace_id,
                    agent_id,
                    source_id,
                    request_id=request_id,
                    actor_user_id=membership.user_id,
                    max_attempts=settings.knowledge_job_max_attempts,
                    queue=settings.knowledge_job_queue,
                )
            except SourceNotFoundError:
                results.append(_result(source_id, "not_found"))
            except SourceDisabledError:
                results.append(_result(source_id, "skipped", reason=_SKIPPED_DISABLED))
            except IngestionJobConflictError:
                results.append(_result(source_id, "skipped", reason=_SKIPPED_BUSY))
            else:
                results.append(_result(source_id, "queued", job_id=job.id))

        elif body.action == "disable":
            # Already disabled is `skipped`, not an error: a retried bulk
            # call must be safe, and the second call's answer for a source
            # the first already handled is "nothing to do", not "you did
            # something wrong". The audit event is `disable_source`'s own,
            # written in the same transaction as the tombstone — which is
            # why a `skipped` row leaves no audit event behind. An event for
            # a skipped source would record an action that never happened.
            try:
                disabled = await repository.disable_source(
                    workspace_id,
                    agent_id,
                    source_id,
                    actor_user_id=membership.user_id,
                    reason=body.reason,
                    request_id=request_id,
                )
            except SourceAlreadyDisabledError:
                results.append(_result(source_id, "skipped", reason=_SKIPPED_ALREADY_DISABLED))
            else:
                results.append(
                    _result(source_id, "not_found") if disabled is None
                    else _result(source_id, "disabled")
                )

        else:
            # An already-enabled source is `enabled`, NOT `skipped`. The
            # asymmetry with disable is deliberate and is §16.4's
            # idempotence rule: enable is a no-op that still returns the row
            # and still audits, so the source really was affected and really
            # does get its event. Reporting it as `skipped` would tell the
            # operator nothing was recorded when something was.
            try:
                enabled = await repository.enable_source(
                    workspace_id,
                    agent_id,
                    source_id,
                    actor_user_id=membership.user_id,
                    reason=body.reason,
                    request_id=request_id,
                    now=now,
                )
            except SourceNotFoundError:
                results.append(_result(source_id, "not_found"))
            else:
                results.append(
                    _result(source_id, "not_found") if enabled is None
                    else _result(source_id, "enabled")
                )

    return {"results": results}
