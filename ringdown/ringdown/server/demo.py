"""Run the Ringdown UI on synthetic data: ``python -m ringdown.server.demo``."""

from __future__ import annotations

import argparse

from .app import run
from .demo_service import DemoService


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ringdown UI on a synthetic four-drive bus. Nothing moves.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-window", action="store_true", help="do not open a window or browser tab")
    ap.add_argument("--step", type=float, default=0.55, help="seconds per simulated tuning move")
    args = ap.parse_args(argv)
    service = DemoService(step_s=args.step)
    try:
        run(service, host=args.host, port=args.port, open_window=not args.no_window)
    finally:
        service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
