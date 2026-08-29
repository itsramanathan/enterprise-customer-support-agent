"""CLI entry point.

    python3 -m tools.controlplane --once --json [--root PATH] [--no-verify]

A1 ships the `--once --json` mode only: build the snapshot, optionally run the
verification engine synchronously, print JSON, exit. The design's server flags
(`--host`, `--port`, and the served HTML) belong to A2.

TODO(A2): add `--host 127.0.0.1` / `--port 8765` and start `server.py`'s
FastAPI app when `--once` is absent. Loopback-by-default is a repo invariant
class (TASK-0007), so the default bind is 127.0.0.1 and must stay so.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

from tools.controlplane import ledger, snapshot as snapshot_mod, verifier as verifier_mod
from tools.controlplane.model import Factory, Unavailable


def _encode(value: Any) -> Any:
    """Make a snapshot JSON-serializable without losing the honest unknowns.

    An `Unavailable` becomes `{"unavailable": "<reason>"}` rather than `null`:
    a consumer must be able to tell "we could not determine this, here is why"
    from "this is genuinely empty".
    """
    if isinstance(value, Unavailable):
        return {"unavailable": value.reason}
    if isinstance(value, Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _encode(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {str(k): _encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def snapshot_to_json(factory: Factory, *, indent: int | None = 2) -> str:
    return json.dumps(_encode(factory), indent=indent, sort_keys=False, default=str)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m tools.controlplane",
        description="Dark Factory control plane — read-only observer over .harness/",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="repository root to observe (default: cwd). Never hardcoded.",
    )
    parser.add_argument(
        "--once", action="store_true", help="build one snapshot and exit (A1 supports only this)"
    )
    parser.add_argument("--json", action="store_true", help="print the snapshot as JSON")
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="skip the verification engine (it takes minutes); fast path only",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if not args.once:
        print(
            "A1 supports --once only; the server (--host/--port) arrives in A2.",
            file=sys.stderr,
        )
        return 2

    root = Path(args.root).resolve()
    config = ledger.load_factory_config(root)

    verification = None
    if not args.no_verify:
        # design.md §6: --once runs the engine SYNCHRONOUSLY, for tests and
        # scripting. It is slow (minutes over this repository) by design.
        primary = config.projects[0]
        cache = verifier_mod.VerifierCache(
            repo_root=primary.root, harness_dir=primary.harness_dir
        )
        verification = cache.refresh_sync()

    factory = snapshot_mod.build_snapshot(
        repo_root=root, factory_config=config, verifier=verification
    )

    if args.json:
        print(snapshot_to_json(factory))
    else:
        for project in factory.projects:
            print(f"{project.project_id}  {project.status}  {project.progress.text}")
            for task in project.tasks:
                print(f"  {task.task_id}  claim={task.status_claim}  derived={task.status_derived}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
