"""W-C acceptance. Actual worker scenarios run in owned process scopes."""

import ast
from dataclasses import replace
from pathlib import Path

import pytest
from test_support.logging_scope import supervise_logging_case

from telemetryhub.infrastructure.diagnostic_admission import VolatileAdmission
from telemetryhub.watchdog import (
    AssessmentResult,
    Availability,
    Capability,
    CapabilityAssessment,
    EvidenceGap,
    Reason,
    Restriction,
)
from telemetryhub.watchdog_monitor import (
    CapabilityStatus,
    ExecutionFailure,
    Lifecycle,
    UnresolvedFailure,
    WatchdogSnapshot,
)

CAP = Capability("logger-fixture", "durable-retention")


def test_wc02_wc05_admission_headroom_separates_protected_slots() -> None:
    view = VolatileAdmission(capacity=3, important_reserve=2).snapshot()
    assert view.important_free == 3
    assert view.routine_free == 1


def test_wc01_safe_consumer_interpretation() -> None:
    from telemetryhub.watchdog import EvidenceWindow

    evidence = EvidenceWindow(8, 4)
    good = AssessmentResult(Availability.AVAILABLE, Reason.OPERATION_CONFIRMED, evidence=evidence)
    assessment = CapabilityAssessment(CAP, 10, 9, good)
    state = WatchdogSnapshot(Lifecycle.RUNNING, 1, (CapabilityStatus(CAP, 10, assessment),))
    assert state.supports_normal_use(CAP, now=12)
    assert not state.supports_normal_use(CAP, now=12.001)  # assessment remains recent
    assert not state.supports_normal_use(CAP, now=None)
    assert not state.supports_normal_use(CAP, now=float("nan"))
    assert not state.supports_normal_use(Capability("other", CAP.name), now=10)
    assert not replace(state, lifecycle=Lifecycle.STOPPING).supports_normal_use(CAP, now=10)
    assert not replace(state, lifecycle=Lifecycle.STOPPED).supports_normal_use(CAP, now=10)
    assert not replace(
        state, lifecycle=Lifecycle.FAILED, execution_failure=ExecutionFailure.CLOCK
    ).supports_normal_use(CAP, now=10)

    def view(**changes: object) -> WatchdogSnapshot:
        return replace(state, capabilities=(replace(state.capabilities[0], **changes),))

    for result in (
        AssessmentResult(
            Availability.DEGRADED, Reason.CAPACITY_EXHAUSTED, Restriction.EXISTING_WORK_ONLY
        ),
        AssessmentResult(Availability.UNAVAILABLE, Reason.DEPENDENCY_UNAVAILABLE),
        AssessmentResult.unknown(EvidenceGap.STALE),
        replace(good, evidence=None),
        replace(good, evidence=EvidenceWindow(9.5, 4)),
    ):
        assert not view(assessment=replace(assessment, result=result)).supports_normal_use(
            CAP, now=10
        )
    assert not view(assessment=None).supports_normal_use(CAP, now=10)
    assert not view(assessment=replace(assessment, acquired_at=None)).supports_normal_use(
        CAP, now=10
    )
    assert not view(assessment_failed=True).supports_normal_use(CAP, now=10)
    assert not view(
        unresolved=(UnresolvedFailure(Reason.INTEGRITY_VIOLATION, 7),)
    ).supports_normal_use(CAP, now=10)


@pytest.mark.parametrize(
    "case",
    ["healthy", "outage", "pressure", "uncertain", "permanent", "retirement", "combined"],
)
def test_wc_integrated(case: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    result = supervise_logging_case(tmp_path, "logger_watchdog_cases", case, deadline=24)
    if not result.cleanup_ok or result.outcome == "timeout":
        request.session.shouldstop = f"Integration scope did not complete safely: {result}"
    assert result.cleanup_ok and result.outcome == "success", result
    assert result.stage["stage"] == "verified", result


def test_wc15_wc17_observation_and_authority_boundaries() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "telemetryhub"
    adapter = source / "logger_watchdog.py"
    assert adapter.is_file()
    for path in source.rglob("*.py"):
        tree = ast.parse(path.read_text())
        imports = {
            name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import | ast.ImportFrom)
            for name in [
                *(alias.name for alias in node.names),
                *([node.module] if isinstance(node, ast.ImportFrom) and node.module else []),
            ]
        }
        if path == adapter:
            assert all(
                name.split(".")[0] not in {"sqlite3", "psycopg", "threading", "socket"}
                for name in imports
            )
            assert all("blob_storage" not in name for name in imports)
            assert all(
                not isinstance(node, ast.Attribute)
                or node.attr
                not in {
                    "persist",
                    "reopen",
                    "retain",
                    "retire",
                    "reconcile",
                    "_journal",
                    "_coordinator",
                }
                for node in ast.walk(tree)
            )
        else:
            assert all("logger_watchdog" not in name.split(".") for name in imports)
