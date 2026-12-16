"""`watchdog` command line: `uv run watchdog dev | demo | eval`."""

import argparse
import sys

from event_watchdog import __version__


def _cmd_dev(args: argparse.Namespace) -> int:
    import os

    import uvicorn

    from event_watchdog.core.config import DEFAULT_WEBHOOK_URL, get_settings

    settings = get_settings()
    host = args.host or settings.host
    port = args.port or settings.port
    if settings.webhook_url == DEFAULT_WEBHOOK_URL:  # the built-in sink runs on our own port
        sink_host = "127.0.0.1" if host == "0.0.0.0" else host
        os.environ["WATCHDOG_WEBHOOK_URL"] = f"http://{sink_host}:{port}/api/v1/sim/webhook-sink"
        get_settings.cache_clear()
    print(f"Event Watchdog {__version__}: http://{host}:{port}  (API docs: /docs)")
    uvicorn.run(
        "event_watchdog.api.app:create_app",
        factory=True,
        host=host,
        port=port,
        reload=args.reload,
        log_config=None,  # our JSON logging is configured by the app
    )
    return 0


def _cmd_generate(args: argparse.Namespace) -> int:
    from datetime import datetime
    from pathlib import Path

    from event_watchdog.generator.engine import DEFAULT_START, run_fast

    start = datetime.fromisoformat(args.start) if args.start else DEFAULT_START
    info = run_fast(
        Path(args.out),
        seed=args.seed,
        hours=args.hours,
        start=start,
        rate_scale=args.rate_scale,
        fmt=args.format,
    )
    print(
        f"wrote {info['lines']} lines to {info['logs']}\n"
        f"wrote {info['incidents']} labeled incidents/noise to {info['ground_truth']}"
    )
    return 0


def _cmd_demo(_: argparse.Namespace) -> int:
    print("demo: not implemented yet (arrives with the generator and dashboard prompts)")
    return 2


def _cmd_eval(_: argparse.Namespace) -> int:
    print("eval: not implemented yet (arrives with the evaluation harness prompt)")
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="watchdog", description="Event Watchdog")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    dev = sub.add_parser("dev", help="run the API and dashboard")
    dev.add_argument("--host", default=None)
    dev.add_argument("--port", type=int, default=None)
    dev.add_argument("--reload", action="store_true", help="auto-reload on code changes")
    dev.set_defaults(func=_cmd_dev)

    gen = sub.add_parser("generate", help="fast mode: write simulated logs + ground truth")
    gen.add_argument("--hours", type=float, default=24.0)
    gen.add_argument("--seed", type=int, default=42)
    gen.add_argument("--out", default="data/generated")
    gen.add_argument("--start", default=None, help="ISO start time (default 2026-01-05T00:00Z)")
    gen.add_argument("--rate-scale", type=float, default=1.0)
    gen.add_argument("--format", choices=["mixed", "json", "text"], default="mixed")
    gen.set_defaults(func=_cmd_generate)

    demo = sub.add_parser("demo", help="preload history, start the app and a live log stream")
    demo.set_defaults(func=_cmd_demo)

    ev = sub.add_parser("eval", help="run the reproducible evaluation")
    ev.set_defaults(func=_cmd_eval)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
