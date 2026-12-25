"""W-A acceptance with local typed facts and deterministic monotonic timing."""

import ast
from dataclasses import FrozenInstanceError, dataclass, replace
from pathlib import Path
from threading import enumerate as active_threads
from typing import cast

import pytest

from telemetryhub.watchdog import (
    AssessmentResult,
    Availability,
    Capability,
    EvidenceGap,
    ObservationTime,
    ProgressCriteria,
    Reason,
    Restriction,
    Watchdog,
    WorkerLifecycle,
    WorkerProgress,
)


@dataclass
class Clock:
    now: float = 100
    calls: int = 0

    def __call__(self) -> float:
        self.calls += 1
        return self.now


@dataclass
class Provider[T]:
    facts: T | EvidenceGap
    calls: int = 0

    def observe(self) -> T | EvidenceGap:
        self.calls += 1
        return self.facts


@dataclass(frozen=True)
class DiagnosticFacts:
    """Synthetic scoped operation facts. These do not define a logger snapshot."""

    observed_at: float | None = 100
    local_commit: bool = True
    downstream_commit: bool = True
    destination_refused: bool = False
    journal_integrity_fault: bool = False
    new_records_refused: bool = False


RETENTION = Capability("logger", "retain-important")
PERSISTENCE = Capability("logger", "persist-downstream")
PROGRESS = Capability("logger", "service-eligible-work")


def retention(facts: DiagnosticFacts, time: ObservationTime) -> AssessmentResult:
    if gap := time.freshness(facts.observed_at, max_age=5):
        return AssessmentResult.unknown(gap)
    # Still-applicable integrity failure dominates even if new commitment evidence is absent.
    if facts.journal_integrity_fault:
        return AssessmentResult(
            Availability.UNAVAILABLE,
            Reason.INTEGRITY_VIOLATION,
            gap=None if facts.local_commit else EvidenceGap.MISSING,
        )
    if not facts.local_commit:
        return AssessmentResult.unknown(EvidenceGap.MISSING)
    if facts.new_records_refused:
        return AssessmentResult(
            Availability.DEGRADED, Reason.CAPACITY_EXHAUSTED, Restriction.EXISTING_WORK_ONLY
        )
    return AssessmentResult(Availability.AVAILABLE, Reason.OPERATION_CONFIRMED)


def persistence(facts: DiagnosticFacts, time: ObservationTime) -> AssessmentResult:
    if gap := time.freshness(facts.observed_at, max_age=2):
        return AssessmentResult.unknown(gap)
    if facts.destination_refused and facts.downstream_commit:
        return AssessmentResult.unknown(EvidenceGap.CONFLICTING)
    if facts.destination_refused:
        return AssessmentResult(Availability.UNAVAILABLE, Reason.DEPENDENCY_UNAVAILABLE)
    if facts.downstream_commit:
        return AssessmentResult(Availability.AVAILABLE, Reason.OPERATION_CONFIRMED)
    return AssessmentResult.unknown(EvidenceGap.MISSING)


def test_wa01_construction_is_inert_and_watchdog_pulls_and_interprets() -> None:
    clock = Clock()
    provider = Provider(DiagnosticFacts())
    criteria_calls: list[tuple[DiagnosticFacts, ObservationTime]] = []

    def criteria(facts: DiagnosticFacts, time: ObservationTime) -> AssessmentResult:
        criteria_calls.append((facts, time))
        return retention(facts, time)

    threads = active_threads()
    watchdog = Watchdog(clock=clock)
    assert clock.calls == provider.calls == len(criteria_calls) == 0
    assert active_threads() == threads
    assessment = watchdog.evaluate(RETENTION, provider, criteria)
    assert provider.calls == len(criteria_calls) == 1
    assert criteria_calls[0][0] is provider.facts
    assert assessment.result.state is Availability.AVAILABLE
    assert assessment.acquired_at == assessment.assessed_at == 100
    assert active_threads() == threads


def test_wa02_identity_and_wa06_independent_retention_during_destination_outage() -> None:
    facts = DiagnosticFacts(downstream_commit=False, destination_refused=True)
    provider = Provider(facts)
    watchdog = Watchdog(clock=Clock())
    local = watchdog.evaluate(RETENTION, provider, retention)
    remote = watchdog.evaluate(PERSISTENCE, provider, persistence)
    assert local.capability == Capability("logger", "retain-important")
    assert remote.capability == Capability("logger", "persist-downstream")
    assert local.result.state is Availability.AVAILABLE
    assert remote.result == AssessmentResult(
        Availability.UNAVAILABLE, Reason.DEPENDENCY_UNAVAILABLE
    )
    provider.facts = replace(facts, new_records_refused=True)
    assert watchdog.evaluate(RETENTION, provider, retention).result == AssessmentResult(
        Availability.DEGRADED, Reason.CAPACITY_EXHAUSTED, Restriction.EXISTING_WORK_ONLY
    )
    provider.facts = replace(
        facts, new_records_refused=True, destination_refused=False, downstream_commit=True
    )
    assert (
        watchdog.evaluate(PERSISTENCE, provider, persistence).result.state is Availability.AVAILABLE
    )


def test_wa03_exact_states_and_degradation_requires_restriction() -> None:
    assert set(Availability.__members__) == {"AVAILABLE", "DEGRADED", "UNAVAILABLE", "UNKNOWN"}
    with pytest.raises(ValueError):
        AssessmentResult(Availability.DEGRADED, Reason.CAPACITY_EXHAUSTED)
    with pytest.raises(ValueError):
        AssessmentResult(
            Availability.AVAILABLE, Reason.OPERATION_CONFIRMED, Restriction.EXISTING_WORK_ONLY
        )


@pytest.mark.parametrize(
    ("facts", "state", "reason", "restriction"),
    [
        (WorkerProgress(100, WorkerLifecycle.RUNNING), Availability.AVAILABLE, Reason.IDLE, None),
        (
            WorkerProgress(100, WorkerLifecycle.RUNNING, pending_since=80, retry_at=105),
            Availability.DEGRADED,
            Reason.RETRY_SCHEDULED,
            Restriction.WAIT_FOR_RETRY,
        ),
        (
            WorkerProgress(100, WorkerLifecycle.RUNNING, pending_since=80, last_progress_at=97),
            Availability.AVAILABLE,
            Reason.PROGRESS_OBSERVED,
            None,
        ),
        (
            WorkerProgress(100, WorkerLifecycle.RUNNING, pending_since=80, last_progress_at=94),
            Availability.UNKNOWN,
            Reason.PROGRESS_NOT_OBSERVED,
            None,
        ),
        (
            WorkerProgress(100, WorkerLifecycle.UNEXPECTED_TERMINATION, pending_since=99),
            Availability.UNAVAILABLE,
            Reason.UNEXPECTED_TERMINATION,
            None,
        ),
        (
            WorkerProgress(100, WorkerLifecycle.STOPPED),
            Availability.UNKNOWN,
            Reason.OBSERVATION_INSUFFICIENT,
            None,
        ),
        (
            WorkerProgress(100, WorkerLifecycle.RUNNING, pending_since=99),
            Availability.UNKNOWN,
            Reason.OBSERVATION_INSUFFICIENT,
            None,
        ),
    ],
)
def test_wa04_idle_backoff_progress_stall_and_termination(
    facts: WorkerProgress, state: Availability, reason: Reason, restriction: Restriction | None
) -> None:
    result = (
        Watchdog(clock=Clock())
        .evaluate(PROGRESS, Provider(facts), ProgressCriteria(max_age=5, max_progress_gap=5))
        .result
    )
    assert (result.state, result.reason, result.restriction) == (state, reason, restriction)


def test_wa05_integrity_failure_during_active_execution_and_transient_refusal() -> None:
    watchdog = Watchdog(clock=Clock())
    assert (
        watchdog.evaluate(
            PROGRESS,
            Provider(WorkerProgress(100, WorkerLifecycle.RUNNING, 90, 100)),
            ProgressCriteria(max_age=5, max_progress_gap=5),
        ).result.state
        is Availability.AVAILABLE
    )
    facts = DiagnosticFacts(
        journal_integrity_fault=True, destination_refused=True, downstream_commit=False
    )
    assert watchdog.evaluate(RETENTION, Provider(facts), retention).result == AssessmentResult(
        Availability.UNAVAILABLE, Reason.INTEGRITY_VIOLATION
    )
    assert watchdog.evaluate(PERSISTENCE, Provider(facts), persistence).result.reason is (
        Reason.DEPENDENCY_UNAVAILABLE
    )


@pytest.mark.parametrize(
    ("facts", "expected_gap"),
    [
        (DiagnosticFacts(observed_at=95), None),
        (DiagnosticFacts(observed_at=94.999), EvidenceGap.STALE),
        (DiagnosticFacts(observed_at=None), EvidenceGap.MISSING),
        (DiagnosticFacts(observed_at=float("nan")), EvidenceGap.INVALID),
        (DiagnosticFacts(observed_at=101), EvidenceGap.INVALID),
        (EvidenceGap.MISSING, EvidenceGap.MISSING),
        (EvidenceGap.INVALID, EvidenceGap.INVALID),
    ],
)
def test_wa07_freshness_and_acquisition_are_independent(
    facts: DiagnosticFacts | EvidenceGap, expected_gap: EvidenceGap | None
) -> None:
    result = Watchdog(clock=Clock()).evaluate(RETENTION, Provider(facts), retention)
    assert result.acquired_at == 100
    assert result.assessed_at == 100
    assert result.result.gap is expected_gap
    assert result.result.state is (Availability.UNKNOWN if expected_gap else Availability.AVAILABLE)


def test_wa07_different_criteria_and_assessment_time() -> None:
    facts = Provider(DiagnosticFacts(observed_at=97))
    watchdog = Watchdog(clock=Clock())
    assert watchdog.evaluate(RETENTION, facts, retention).result.state is Availability.AVAILABLE
    assert watchdog.evaluate(PERSISTENCE, facts, persistence).result.gap is EvidenceGap.STALE
    clock_ticks = iter((100.0, 100.125))
    timed = Watchdog(clock=lambda: next(clock_ticks)).evaluate(
        RETENTION, Provider(DiagnosticFacts(observed_at=95)), retention
    )
    assert (timed.acquired_at, timed.assessed_at) == (100.0, 100.125)
    assert timed.result.gap is EvidenceGap.STALE


def test_wa08_provider_exception_is_uncertainty_and_independence() -> None:
    class FailedProvider:
        def observe(self) -> DiagnosticFacts:
            raise RuntimeError("synthetic-private-provider-message")

    watchdog = Watchdog(clock=Clock())
    result = watchdog.evaluate(PERSISTENCE, FailedProvider(), persistence)
    assert result.result == AssessmentResult.unknown(EvidenceGap.ACQUISITION_FAILED)
    assert result.acquired_at is None and result.assessed_at == 100
    assert "synthetic-private-provider-message" not in repr(result)
    assert watchdog.evaluate(RETENTION, Provider(DiagnosticFacts()), retention).result.state is (
        Availability.AVAILABLE
    )


def test_wa08_process_control_propagates() -> None:
    class InterruptedProvider:
        def observe(self) -> DiagnosticFacts:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        Watchdog(clock=Clock()).evaluate(RETENTION, InterruptedProvider(), retention)


def test_wa09_recovery_requires_relevant_positive_evidence() -> None:
    clock = Clock()
    watchdog = Watchdog(clock=clock)
    provider = Provider(DiagnosticFacts(downstream_commit=False, destination_refused=True))
    assert (
        watchdog.evaluate(PERSISTENCE, provider, persistence).result.state
        is Availability.UNAVAILABLE
    )
    provider.facts = DiagnosticFacts(downstream_commit=False)
    assert watchdog.evaluate(PERSISTENCE, provider, persistence).result.gap is EvidenceGap.MISSING
    provider.facts = DiagnosticFacts(destination_refused=True)
    assert (
        watchdog.evaluate(PERSISTENCE, provider, persistence).result.gap is EvidenceGap.CONFLICTING
    )
    clock.now = 103
    provider.facts = DiagnosticFacts()
    assert watchdog.evaluate(PERSISTENCE, provider, persistence).result.gap is EvidenceGap.STALE

    provider.facts = DiagnosticFacts(
        observed_at=103, journal_integrity_fault=True, local_commit=False
    )
    assert (
        watchdog.evaluate(PERSISTENCE, provider, persistence).result.state is Availability.AVAILABLE
    )
    failure = watchdog.evaluate(RETENTION, provider, retention).result
    assert failure.state is Availability.UNAVAILABLE
    assert failure.reason is Reason.INTEGRITY_VIOLATION and failure.gap is EvidenceGap.MISSING
    # In this fixture a fresh local commit follows verified reconciliation of the fault.
    provider.facts = DiagnosticFacts(observed_at=103)
    assert watchdog.evaluate(RETENTION, provider, retention).result.state is Availability.AVAILABLE


def test_wa09_retry_expiry_is_not_recovery_and_progress_boundary_is_inclusive() -> None:
    criteria = ProgressCriteria(max_age=5, max_progress_gap=5)
    clock = Clock()
    watchdog = Watchdog(clock=clock)
    provider = Provider(WorkerProgress(100, WorkerLifecycle.RUNNING, 80, 95, 101))
    assert watchdog.evaluate(PROGRESS, provider, criteria).result.state is Availability.DEGRADED
    clock.now = 101
    assert watchdog.evaluate(PROGRESS, provider, criteria).result.state is Availability.UNKNOWN
    clock.now = 107
    provider.facts = WorkerProgress(107, WorkerLifecycle.RUNNING, 80, 102, 101)
    assert watchdog.evaluate(PROGRESS, provider, criteria).result.state is Availability.AVAILABLE
    clock.now = 107.001
    assert (
        watchdog.evaluate(PROGRESS, provider, criteria).result.reason
        is Reason.PROGRESS_NOT_OBSERVED
    )


def test_wa09_contradictory_progress_is_uncertain() -> None:
    criteria = ProgressCriteria(max_age=5, max_progress_gap=5)
    provider = Provider(WorkerProgress(100, WorkerLifecycle.RUNNING, retry_at=101))
    result = Watchdog(clock=Clock()).evaluate(PROGRESS, provider, criteria).result
    assert result == AssessmentResult.unknown(EvidenceGap.CONFLICTING)


def test_wa10_result_and_evidence_are_immutable_and_bounded() -> None:
    provider = Provider(DiagnosticFacts())
    watchdog = Watchdog(clock=Clock())
    original = watchdog.evaluate(RETENTION, provider, retention)
    for target, field in (
        (original, "result"),
        (original.result, "reason"),
        (original.capability, "subsystem"),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(target, field, "synthetic-private-payload")
    with pytest.raises(ValueError):
        Capability("x" * 65, "retain-important")
    with pytest.raises(ValueError):
        AssessmentResult(Availability.AVAILABLE, cast(Reason, "synthetic-private-payload"))
    provider.facts = EvidenceGap.MISSING
    for _ in range(20):
        assert (
            watchdog.evaluate(RETENTION, provider, retention).result.state is Availability.UNKNOWN
        )
    assert original.result.state is Availability.AVAILABLE
    assert Watchdog.__slots__ == ("_clock",)


def test_wa11_assessment_needs_no_logger_or_destination() -> None:
    watchdog = Watchdog(clock=Clock())

    def criterion(count: int, _: ObservationTime) -> AssessmentResult:
        if count == 1:
            return AssessmentResult(Availability.AVAILABLE, Reason.OPERATION_CONFIRMED)
        return AssessmentResult.unknown(EvidenceGap.MISSING)

    assert watchdog.evaluate(
        Capability("fixture", "local"), Provider(1), criterion
    ).result.state is (Availability.AVAILABLE)


def test_wa12_dependency_and_activation_boundaries() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "telemetryhub"
    for path in source.rglob("*.py"):
        imports = set()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.add(node.module or "")
                imports.update(f"{node.module or ''}.{alias.name}" for alias in node.names)
        if path.name == "watchdog.py":
            assert {name.split(".")[0] for name in imports} <= {
                "collections",
                "dataclasses",
                "enum",
                "re",
                "sys",
                "typing",
            }
        elif path not in (source / "watchdog_monitor.py", source / "logger_watchdog.py"):
            assert all("watchdog" not in name.split(".") for name in imports)
