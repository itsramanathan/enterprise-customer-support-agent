"""TASK-0015 (`docs/specs/phase2-contracts.md` §15.6, ADR 0003 rule 4) —
the one explicit, human-triggered entry point into URL synchronisation:

    POST /api/v1/workspaces/{ws}/agents/{aid}/knowledge/sync

**Why a separate module from `routes/knowledge.py`.** The URL path is
exactly ADR 0003 rule 4's and is unchanged; only the Python module
differs. `routes/knowledge.py` is the knowledge slice's own surface and is
edited by a different concurrent workstream, so this handler lives here to
keep the two from opening one file. Nothing about the routing depends on
the split: the router below carries the same prefix `routes/knowledge.py`'s
does, and is mounted from `routes/v1.py`.

**`agent_sync` is the name of a REQUEST, not of a job** (§15.6, decided
2026-08-30). This route fans out directly to one `source_sync` row per
eligible URL source and **no `agent_sync` row is ever persisted**, so
`agent_sync` is deliberately absent from the worker's closed supported-kind
set (`adapters/knowledge/ingestion_pipeline.py`). The consequence worth
stating: there is no half-finished fan-out for a worker to resume after a
crash, and no second place where the same fan-out could be performed
differently.

**Enqueue-only.** This handler inserts `queued` rows and returns. It
constructs no runner, imports no stage code, and transitions no job — the
worker process is the only thing that runs one (§11.2's enqueue-only edge,
whose static proof is `tests/invariants/
test_knowledge_api_never_executes_jobs.py`).

**No `409`, and no `source_ids` field.** §11's supersession `409` is about
a duplicate enqueue of one *named* source while another job for it is
running. This route names no source — the caller cannot select a subset —
so that precondition cannot arise here, and §15.6 accordingly specifies
`202` with `already_queued` as the whole answer for "some of these were
already in flight". §11's rule is untouched and still applies where it
lives, on `POST .../sources/{source_id}/train`. `SyncAgentBody` is
therefore an empty model: it exists so the route declares a typed body
(`tests/invariants/test_mutating_routes_typed_body.py`) and so a future
field can be added without a breaking wire change, not because there is a
field to carry today.

**Idempotency is structural.** `repository.enqueue_agent_syncs` leans on
`0008`'s partial unique index `ux_ingestion_jobs_one_open_per_source`
(`ON CONFLICT ... DO NOTHING`), not on a check-then-insert this handler
performs. Two admins posting simultaneously therefore cannot double-enqueue
a source — which is why the split between `enqueued` and `already_queued`
is computed inside that one repository transaction and simply serialized
here.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from enterprise_support_agent.api.config import Settings, get_request_settings
from enterprise_support_agent.api.repository import MembershipRow, WorkspaceAgentRepository
from enterprise_support_agent.api.request_context import get_request_id
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy as get_repository
from enterprise_support_agent.api.tenancy import require_membership

# NOT `/api/v1/...`: this router is mounted INTO `routes/v1.py`'s router,
# which already carries `prefix="/api/v1"`, so repeating it here would
# register `/api/v1/api/v1/...` — a path that satisfies every route-count
# assertion while 404ing every real request. `routes/knowledge.py` spells
# the full prefix because it is mounted on the app directly.
router = APIRouter(prefix="/workspaces/{workspace_id}/agents/{agent_id}/knowledge")


class SyncAgentBody(BaseModel):
    """§15.6 defines no request fields. Present as a typed model rather
    than as no body at all so this mutating route satisfies the repo-wide
    typed-body rule and so the wire contract has somewhere to grow; see
    this module's docstring for why a `source_ids` selector is NOT part of
    it."""


@router.post("/sync", status_code=202)
async def sync_agent_sources(
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    body: SyncAgentBody = SyncAgentBody(),
    membership: MembershipRow = Depends(require_membership("admin")),
    repository: WorkspaceAgentRepository = Depends(get_repository),
    settings: Settings = Depends(get_request_settings),
) -> dict[str, list[str]]:
    """§15.6. **admin+** (`owner` clears the same floor), audited,
    enqueue-only, `202`.

    `_require_agent` first, so an agent in another workspace and an agent
    that does not exist produce the identical `404` every other route here
    produces (`tests/invariants/test_route_indistinguishability.py`).

    The actor is the CALLING admin, never `api/seed.py`'s `SYSTEM_USER_ID`
    — that identity belongs to the nightly sweep's rows only (§11.1), and
    `tests/api/test_seed.py` records why the two must not be collapsed:
    an operator reading the audit trail has to be able to tell a human
    request from a scheduled one.

    `max_attempts` and `queue` come off `Settings` rather than being
    literals here, the same discipline `enqueue_due_source_syncs`'
    signature enforces on the scheduler.
    """
    # Imported inside the handler, not at module scope: `routes/v1.py`
    # mounts this router at the bottom of its own module, so a top-level
    # import here would close a `v1 -> knowledge_sync -> v1` cycle that
    # both mypy and (on a different import order) the interpreter refuse.
    # Reused rather than re-implemented so this route's 404 stays
    # byte-identical to every other agent-scoped route's.
    from enterprise_support_agent.api.routes.v1 import _require_agent

    await _require_agent(repository, workspace_id, agent_id)
    result = await repository.enqueue_agent_syncs(
        workspace_id,
        agent_id,
        max_attempts=settings.knowledge_job_max_attempts,
        queue=settings.knowledge_job_queue,
        requested_by=membership.user_id,
        # TASK-0015.2: the repository writes this route's single
        # knowledge.sync_requested audit row inside the same transaction
        # as the fan-out, so it needs this request's id — the same
        # get_request_id() every other mutating knowledge route passes.
        request_id=get_request_id(),
    )
    return {
        "enqueued": [str(job_id) for job_id in result.enqueued],
        "already_queued": [str(source_id) for source_id in result.already_queued],
    }
