"""Host-local supervised launcher for the unchanged concurrency worker wire protocol."""

import argparse
import sys
from pathlib import Path

from test_support.supervisor import TestProcessSupervisor
from test_support.watchdogs import Watchdogs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--overall-timeout", type=float, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    result = TestProcessSupervisor(
        timeout=args.overall_timeout, cleanup=Watchdogs.from_environment().cleanup
    ).run(
        [sys.executable, "-m", "blob_storage.concurrency_worker"],
        args.artifacts,
        identity="host-local Group C worker",
        relay=True,
    )
    print(
        f"Worker supervision: {result.outcome}; cleanup_ok={result.cleanup_ok}; evidence={result.artifacts}",
        file=sys.stderr,
    )
    if result.outcome != "success" or not result.cleanup_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
