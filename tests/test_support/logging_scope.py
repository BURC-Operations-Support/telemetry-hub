"""Use the approved process supervisor for potentially blocking logging checks."""

import sys
from pathlib import Path

from .supervisor import SupervisionResult, TestProcessSupervisor
from .watchdogs import Watchdogs


def supervise_logging_case(
    tmp_path: Path, module: str, case: str, *, deadline: float | None = None
) -> SupervisionResult:
    """Own the entire child, including threads blocked during executor cleanup."""
    limits = Watchdogs.from_environment()
    return TestProcessSupervisor(
        timeout=limits.local if deadline is None else deadline, cleanup=limits.cleanup
    ).run([sys.executable, "-m", module, case], tmp_path / case, identity=f"logging-{case}")


def run_logging_case(tmp_path: Path, module: str, case: str) -> str:
    """Require both completion of the assertions and verified process cleanup."""
    result = supervise_logging_case(tmp_path, module, case)
    assert result.cleanup_ok and result.outcome == "success", result
    return (Path(result.artifacts) / "stdout.log").read_text()
