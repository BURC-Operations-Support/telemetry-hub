"""Disposable local emulation of a host-local relay supervisor."""

import sys
from pathlib import Path

from .supervisor import TestProcessSupervisor

if __name__ == "__main__":
    case = sys.argv[2] if len(sys.argv) == 3 else "stream"
    assert case in ("stream", "stream-normal")
    result = TestProcessSupervisor(timeout=4, cleanup=3).run(
        [sys.executable, "-m", "test_support.synthetic_scenarios", case],
        Path(sys.argv[1]),
        identity="synthetic relay",
        relay=True,
    )
    sys.exit(0 if result.outcome == "success" and result.cleanup_ok else 1)
