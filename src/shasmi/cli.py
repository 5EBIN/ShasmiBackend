"""`shasmi` command: `shasmi serve` runs the API (Electron starts the same command in desktop-lite);
`shasmi worker` runs background jobs for the CLOUD profile (settings from the environment)."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading

from shasmi.profiles import Profile

__all__ = ["main"]


def _serve(profile: Profile, host: str, port: int) -> None:
    import uvicorn  # noqa: PLC0415 - optional at import time

    from shasmi.api.app import create_app  # noqa: PLC0415

    if profile is Profile.CLOUD:
        from shasmi.profiles.cloud import cloud, cloud_platform  # noqa: PLC0415

        c = cloud(os.environ)
        uvicorn.run(create_app(profile, cloud_platform(c), c.adapters), host=host, port=port)
    else:
        uvicorn.run(create_app(profile), host=host, port=port)


def _worker(once: bool, idle: float) -> int:
    from shasmi.modules.job_registry import job_handlers  # noqa: PLC0415
    from shasmi.platform.jobs import run_due, run_worker  # noqa: PLC0415
    from shasmi.profiles.cloud import cloud, worker_runtime  # noqa: PLC0415

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    c = cloud(os.environ)
    rt, handlers = worker_runtime(c), job_handlers(c.adapters)
    if once:
        logging.getLogger("shasmi.worker").info("pass: %s", run_due(rt, handlers))
        return 0
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):  # ECS and Docker send SIGTERM, then SIGKILL after the grace
        signal.signal(sig, lambda *_: stop.set())
    logging.getLogger("shasmi.worker").info("stopped: %s", run_worker(rt, handlers, stop, idle=idle))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(prog="shasmi")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the API")
    serve.add_argument("--profile", choices=[p.value for p in Profile], default=Profile.TEST.value)
    serve.add_argument("--host", default="127.0.0.1")  # loopback only unless set
    serve.add_argument("--port", type=int, default=8787)
    worker = sub.add_parser("worker", help="run background jobs (CLOUD profile)")
    worker.add_argument("--once", action="store_true", help="one pass, then exit")
    worker.add_argument("--idle", type=float, default=2.0, help="seconds to wait when no job is ready")
    args = parser.parse_args(argv)
    if args.command == "serve":
        _serve(Profile(args.profile), args.host, args.port)
        return 0
    return _worker(args.once, args.idle)


if __name__ == "__main__":
    raise SystemExit(main())
