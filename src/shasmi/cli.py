"""`shasmi` command: `shasmi serve` runs the API (Electron starts the same command in desktop-lite)."""

from __future__ import annotations

import argparse

from shasmi.profiles import Profile

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(prog="shasmi")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the API")
    serve.add_argument("--profile", choices=[p.value for p in Profile], default=Profile.TEST.value)
    serve.add_argument("--host", default="127.0.0.1")  # loopback only unless set
    serve.add_argument("--port", type=int, default=8787)
    args = parser.parse_args(argv)
    if args.command == "serve":
        import uvicorn  # noqa: PLC0415 - optional at import time

        from shasmi.api.app import create_app  # noqa: PLC0415

        uvicorn.run(create_app(Profile(args.profile)), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
