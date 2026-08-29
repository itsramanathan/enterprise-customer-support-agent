"""CLI entry point.

    python3 -m tools.controlplane --once --json [--root PATH] [--no-verify]
    python3 -m tools.controlplane serve [--root PATH] [--host H] [--port P] [--no-verify]

`--once --json` (A1) builds one snapshot, optionally runs the verification
engine synchronously, prints JSON, exits — used by tests and scripting.
Without `--once`, the CLI starts `server.py`'s FastAPI app under uvicorn
(A2): `--host` defaults to `127.0.0.1` (loopback-by-default is a repo
invariant class, TASK-0007, and stays so here), `--port` defaults to 8765.
The verification engine runs in the background in server mode rather than
blocking startup, since it takes minutes over a real repository.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

from tools.controlplane import ledger, snapshot as snapshot_mod, stall, verifier as verifier_mod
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
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="bind address for `serve` (default 127.0.0.1 — loopback by default, TASK-0007)",
    )
    parser.add_argument(
        "--port", type=int, default=8765, help="bind port for `serve` (default 8765)"
    )
    parser.add_argument(
        "--watch-interval",
        type=float,
        default=10.0,
        help=(
            "seconds between automatic snapshot-refresh checks in `serve` mode "
            "(default 10); 0 disables the watcher"
        ),
    )
    parser.add_argument(
        "--stall-minutes",
        type=float,
        default=stall.DEFAULT_STALL_MINUTES,
        help=(
            "minutes of no observed activity before a `running`/`in-progress`/`gated` "
            f"record is flagged stalled (default {stall.DEFAULT_STALL_MINUTES:g})"
        ),
    )
    return parser


def _serve(
    *,
    root: Path,
    host: str,
    port: int,
    verify: bool,
    watch_interval: float,
    stall_minutes: float,
) -> int:
    import uvicorn

    from tools.controlplane.server import create_app

    app = create_app(
        factory_root=root, verify=verify, watch_interval=watch_interval, stall_minutes=stall_minutes
    )
    url = f"http://{host}:{port}/"
    print(f"Dark Factory control plane serving {root} at {url}", file=sys.stderr)
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    root = Path(args.root).resolve()

    if not args.once:
        return _serve(
            root=root,
            host=args.host,
            port=args.port,
            verify=not args.no_verify,
            watch_interval=args.watch_interval,
            stall_minutes=args.stall_minutes,
        )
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
        repo_root=root, factory_config=config, verifier=verification, stall_minutes=args.stall_minutes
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
