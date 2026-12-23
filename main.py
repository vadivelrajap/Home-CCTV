#!/usr/bin/env python3
"""Raspberry Pi CCTV — service entry point.

Usage:
    python3 main.py            # run in foreground (Ctrl+C to quit)
    sudo systemctl start cctv  # production: managed by systemd
"""

from __future__ import annotations

import sys

from cctv.orchestrator import Orchestrator
from cctv.web.app import run_web


def main() -> int:
    orch = Orchestrator()
    orch.start()
    try:
        run_web(orch)  # blocks serving HTTP
    except KeyboardInterrupt:
        pass
    finally:
        orch.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
