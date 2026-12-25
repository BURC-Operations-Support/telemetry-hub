"""Pull-only criteria for the accepted L-A through L-C diagnostic pipeline."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from telemetryhub.diagnostic_delivery import DeliveryStatus
from telemetryhub.diagnostic_journal import JournalFailure
from telemetryhub.infrastructure.diagnostic_delivery import FailureObservation
from telemetryhub.infrastructure.diagnostic_workers import (
    DeliveryWorkers,
    WorkerSnapshot,
    WorkerState,
)
from telemetryhub.watchdog import (
    AssessmentCriteria,
    AssessmentResult,
    Availability,
    Capability,
    EvidenceGap,
    EvidenceWindow,
    ObservationTime,
    Reason,
    Restriction,
)
from telemetryhub.watchdog_monitor import MonitorRule, ObservationGroup


class LoggerCapability(StrEnum):
    ROUTINE_ADMISSION = "routine-admission"
    IMPORTANT_ADMISSION = "important-admission"
    DURABLE_RETENTION = "durable-retention"
    DOWNSTREAM_PERSISTENCE = "downstream-persistence"
    VERIFIED_RETIREMENT = "verified-retirement"


@dataclass(frozen=True, slots=True)
class LoggerEvidenceAges:
    """Explicit inclusive source-evidence ages in seconds. No production defaults."""

    admission: float
    retention: float
    persistence: float
    retirement: float

    def __post_init__(self) -> None:
        for value in (self.admission, self.retention, self.persistence, self.retirement):
            if type(value) not in (int, float) or not 0 <= value < float("inf"):
                raise ValueError("Require finite nonnegative logger evidence ages.")


@dataclass(frozen=True, slots=True)
class LoggerObservation:
    """Timestamp of the local pull and independently maintained owner facts."""

    sampled_since: float
    workers: WorkerSnapshot


@dataclass(frozen=True, slots=True)
class LoggerObservations:
    """Borrow the read-only worker view. No owner resources are opened or borrowed."""

    workers: DeliveryWorkers
    clock: Callable[[], float]

    def observe(self) -> LoggerObservation:
        sampled_since = self.clock()
        return LoggerObservation(sampled_since, self.workers.state())


def logger_observation_group(
    *,
    subsystem: str,
    source: LoggerObservations,
    ages: LoggerEvidenceAges,
    max_assessment_age: float,
) -> ObservationGroup[LoggerObservation]:
    """Bind five decision scopes to the same local read, without activation.

    Consequential findings have no in-instance recovery predicate. The accepted
    workers provide no repair proof for permanent integrity or execution faults.
    """
    criteria: tuple[tuple[LoggerCapability, AssessmentCriteria[LoggerObservation]], ...] = (
        (LoggerCapability.ROUTINE_ADMISSION, _admission(ages.admission, routine=True)),
        (LoggerCapability.IMPORTANT_ADMISSION, _admission(ages.admission, routine=False)),
        (LoggerCapability.DURABLE_RETENTION, _retention(ages.retention)),
        (LoggerCapability.DOWNSTREAM_PERSISTENCE, _persistence(ages.persistence)),
        (LoggerCapability.VERIFIED_RETIREMENT, _retirement(ages.retirement)),
    )
    return ObservationGroup(
        source,
        tuple(
            MonitorRule(Capability(subsystem, scope.value), criterion, max_assessment_age)
            for scope, criterion in criteria
        ),
    )


def _available(
    time: ObservationTime, since: float | None, max_age: float, reason: Reason
) -> AssessmentResult:
    if since is None:
        return AssessmentResult.unknown(EvidenceGap.MISSING)
    if gap := time.freshness(since, max_age=max_age):
        return AssessmentResult.unknown(gap)
    return AssessmentResult(Availability.AVAILABLE, reason, evidence=EvidenceWindow(since, max_age))


def _unavailable(reason: Reason) -> AssessmentResult:
    return AssessmentResult(Availability.UNAVAILABLE, reason)


def _unknown(reason: Reason, gap: EvidenceGap = EvidenceGap.MISSING) -> AssessmentResult:
    return AssessmentResult(Availability.UNKNOWN, reason, gap=gap)


def _admission(max_age: float, *, routine: bool) -> AssessmentCriteria[LoggerObservation]:
    def assess(facts: LoggerObservation, time: ObservationTime) -> AssessmentResult:
        snapshot = facts.workers.admission
        if snapshot is None:
            return AssessmentResult.unknown(EvidenceGap.MISSING)
        free = snapshot.routine_free if routine else snapshot.important_free
        if free is None:
            return AssessmentResult.unknown(EvidenceGap.MISSING)
        if gap := time.freshness(facts.sampled_since, max_age=max_age):
            return AssessmentResult.unknown(gap)
        if free == 0:
            return _unavailable(Reason.CAPACITY_EXHAUSTED)
        return _available(time, facts.sampled_since, max_age, Reason.ADMISSION_HEADROOM)

    return assess


_JOURNAL_INTEGRITY = (
    JournalFailure.STRUCTURAL,
    JournalFailure.INCOMPATIBLE,
    JournalFailure.IDENTITY,
)
_RECORD_INTEGRITY = (JournalFailure.CONFLICT, JournalFailure.RECORD_INTEGRITY)


def _owner(worker: WorkerState, *, stopping: bool) -> AssessmentResult | None:
    if worker.finished and worker.failure is not None:
        return _unavailable(Reason.UNEXPECTED_TERMINATION)
    if stopping or not worker.running:
        return AssessmentResult.unknown(EvidenceGap.MISSING)
    return None


def _journal_boundary(view: WorkerSnapshot) -> AssessmentResult | None:
    coordinator, schedule = view.coordinator, view.schedule
    failures = (
        coordinator.staging_failure,
        coordinator.selection_failure,
        coordinator.retirement_failure,
    )
    if any(failure and failure.category in _JOURNAL_INTEGRITY for failure in failures):
        return _unavailable(Reason.INTEGRITY_VIOLATION)
    if schedule is not None and schedule.journal_unsafe:
        reason = (
            Reason.INTEGRITY_VIOLATION
            if schedule.journal_degraded in _JOURNAL_INTEGRITY
            else Reason.DEPENDENCY_UNAVAILABLE
        )
        return _unavailable(reason)
    return _owner(view.journal, stopping=view.stop_requested)


def _journal_failure(failure: FailureObservation) -> AssessmentResult:
    category = failure.category
    if category in _RECORD_INTEGRITY or category in _JOURNAL_INTEGRITY:
        return _unavailable(Reason.INTEGRITY_VIOLATION)
    if category == JournalFailure.STORAGE_FULL:
        return _unavailable(Reason.PHYSICAL_STORAGE_FULL)
    if category == JournalFailure.UNCERTAIN:
        return _unknown(Reason.COMMITMENT_UNCERTAIN)
    if category == JournalFailure.CAPACITY:
        return AssessmentResult(
            Availability.DEGRADED, Reason.CAPACITY_EXHAUSTED, Restriction.EXISTING_WORK_ONLY
        )
    return _unavailable(Reason.DEPENDENCY_UNAVAILABLE)


def _retention(max_age: float) -> AssessmentCriteria[LoggerObservation]:
    def assess(facts: LoggerObservation, time: ObservationTime) -> AssessmentResult:
        view = facts.workers
        if failure := _journal_boundary(view):
            return failure
        staging = view.coordinator.staging_failure
        if staging and staging.category in _RECORD_INTEGRITY:
            return _journal_failure(staging)
        if view.schedule and view.schedule.journal_reopen_required:
            return _unknown(Reason.COMMITMENT_UNCERTAIN)
        if (
            view.coordinator.retirement_failure
            and view.coordinator.retirement_failure.category == JournalFailure.UNCERTAIN
        ):
            return _unknown(Reason.COMMITMENT_UNCERTAIN)
        if staging is not None:
            return _journal_failure(staging)
        return _available(time, view.progress.retained_at, max_age, Reason.OPERATION_CONFIRMED)

    return assess


def _persistence(max_age: float) -> AssessmentCriteria[LoggerObservation]:
    def assess(facts: LoggerObservation, time: ObservationTime) -> AssessmentResult:
        view = facts.workers
        delivery = view.coordinator
        if (view.schedule and view.schedule.destination_degraded) or any(
            issue.status is DeliveryStatus.CONFLICT for issue in delivery.issues
        ):
            return _unavailable(Reason.INTEGRITY_VIOLATION)
        if failure := _owner(view.destination, stopping=view.stop_requested):
            return failure
        if delivery.attempt_deadline is not None and not delivery.retirement_pending:
            return _unknown(
                Reason.PROGRESS_NOT_OBSERVED
                if time.assessed_at >= delivery.attempt_deadline
                else Reason.OPERATION_PENDING
            )
        if delivery.issues:
            if any(issue.status is DeliveryStatus.UNCERTAIN for issue in delivery.issues):
                return _unknown(Reason.COMMITMENT_UNCERTAIN)
            if len(delivery.issues) < delivery.last_outcome_size:
                return AssessmentResult.unknown(EvidenceGap.MISSING)
            if gap := time.freshness(view.progress.destination_outcome_since, max_age=max_age):
                return AssessmentResult.unknown(gap)
            return _unavailable(Reason.DEPENDENCY_UNAVAILABLE)
        return _available(time, view.progress.confirmed_since, max_age, Reason.OPERATION_CONFIRMED)

    return assess


def _retirement(max_age: float) -> AssessmentCriteria[LoggerObservation]:
    def assess(facts: LoggerObservation, time: ObservationTime) -> AssessmentResult:
        view = facts.workers
        if failure := _journal_boundary(view):
            return failure
        if retirement := view.coordinator.retirement_failure:
            return _journal_failure(retirement)
        if selection := view.coordinator.selection_failure:
            return _journal_failure(selection)
        if view.schedule and view.schedule.journal_reopen_required:
            return _unknown(Reason.COMMITMENT_UNCERTAIN)
        if view.coordinator.retirement_pending:
            return _unknown(Reason.OPERATION_PENDING)
        return _available(time, view.progress.retired_at, max_age, Reason.OPERATION_CONFIRMED)

    return assess
