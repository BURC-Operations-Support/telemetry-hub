"""W-B behavioural cases run only in a disposable supervised process."""

import ast
import sys
from pathlib import Path

import pytest
from test_support.supervisor import TestProcessSupervisor


@pytest.mark.parametrize(
    "case",
    [
        "wb01_unresolved",
        "wb02_execution_failure",
        "wb03_worker_ownership",
        "wb04_periodic",
        "wb05_immutable_publication",
        "wb06_freshness",
        "wb07_generation",
        "wb08_notification_races",
        "wb09_diagnostics",
        "wb10_diagnostic_isolation",
        "wb11_lifecycle",
        "wb12_blocked_provider",
        "wb13_concurrent_consumers",
        "wb14_continuity",
    ],
)
def test_watchdog_behavior(case: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    result = TestProcessSupervisor(timeout=18, cleanup=5).run(
        [sys.executable, "-m", "watchdog_monitor_cases", case],
        tmp_path / "supervision",
        identity=case,
    )
    if not result.cleanup_ok or result.outcome == "timeout":
        request.session.shouldstop = f"Watchdog test scope did not complete safely: {result}"
    assert result.cleanup_ok and result.outcome == "success", result
    assert result.stage["stage"] == "verified", result


def test_wb15_authority_and_import_boundaries() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "telemetryhub"
    monitor = source / "watchdog_monitor.py"
    for path in source.rglob("*.py"):
        modules = set()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                modules.add(node.module or "")
                modules.update(f"{node.module or ''}.{alias.name}" for alias in node.names)
        if path == monitor:
            assert all(
                name.split(".")[0]
                in {
                    "collections",
                    "dataclasses",
                    "enum",
                    "threading",
                    "time",
                    "typing",
                    "sys",
                    "telemetryhub",
                }
                for name in modules
            )
            assert all(
                name.startswith(("telemetryhub.operational_logging", "telemetryhub.watchdog"))
                for name in modules
                if name.startswith("telemetryhub")
            )
        elif path != source / "logger_watchdog.py":
            assert all("watchdog_monitor" not in name.split(".") for name in modules)
