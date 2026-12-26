"""`shasmi` command: `shasmi serve` runs the API (Electron starts the same command in desktop-lite);
`shasmi worker` runs background jobs and `shasmi relay` sends outbox events, for the CLOUD profile
(settings from the environment). Run one relay per database so events go out in the order written."""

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


def _loop(command: str, once: bool, idle: float) -> int:
    from shasmi.modules.event_registry import event_handlers  # noqa: PLC0415
    from shasmi.modules.job_registry import job_handlers  # noqa: PLC0415
    from shasmi.platform import jobs  # noqa: PLC0415
    from shasmi.profiles.cloud import cloud, worker_runtime  # noqa: PLC0415

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    log = logging.getLogger(f"shasmi.{command}")
    c = cloud(os.environ)
    rt = worker_runtime(c)
    events, kinds = event_handlers(c.adapters, rt, c.settings.app_url), job_handlers(c.adapters)
    relay = command == "relay"

    def one() -> dict[str, int]:
        return jobs.relay_outbox(rt, events) if relay else jobs.run_due(rt, kinds)

    def forever(stop: threading.Event) -> dict[str, int]:
        if relay:
            return jobs.run_loop(lambda: jobs.relay_outbox(rt, events), stop, idle, 30.0, "relay")
        return jobs.run_worker(rt, kinds, stop, idle=idle)

    if once:
        log.info("pass: %s", one())
        return 0
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):  # ECS and Docker send SIGTERM, then SIGKILL after the grace
        signal.signal(sig, lambda *_: stop.set())
    log.info("stopped: %s", forever(stop))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(prog="shasmi")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the API")
    serve.add_argument("--profile", choices=[p.value for p in Profile], default=Profile.TEST.value)
    serve.add_argument("--host", default="127.0.0.1")  # loopback only unless set
    serve.add_argument("--port", type=int, default=8787)
    for name, text in (("worker", "run background jobs"), ("relay", "send outbox events to their handlers")):
        loop = sub.add_parser(name, help=f"{text} (CLOUD profile)")
        loop.add_argument("--once", action="store_true", help="one pass, then exit")
        loop.add_argument("--idle", type=float, default=2.0, help="seconds to wait when nothing is ready")
    args = parser.parse_args(argv)
    if args.command == "serve":
        _serve(Profile(args.profile), args.host, args.port)
        return 0
    return _loop(args.command, args.once, args.idle)


if __name__ == "__main__":
    raise SystemExit(main())
