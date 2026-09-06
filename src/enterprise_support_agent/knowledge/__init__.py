"""Standalone entry points that compose the Knowledge module's ports and
adapters WITHOUT importing FastAPI (TASK-0010, ADR 0038). Today this
holds `ingestion_worker` (the compose `worker` service,
`python -m enterprise_support_agent.knowledge.ingestion_worker`);
`sync_due`/`sync_scheduler` (contracts §11.4) land with TASK-0015/0016.
"""
from __future__ import annotations
