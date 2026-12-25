"""Synchronous capability assessment. See docs/work-packages/watchdog.md."""

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from re import fullmatch
from sys import float_info
from typing import Protocol


class Availability(StrEnum):
    AVAILABLE = "available"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class EvidenceGap(StrEnum):
    MISSING = "missing"
    INVALID = "invalid"
    STALE = "stale"
    CONFLICTING = "conflicting"
    ACQUISITION_FAILED = "acquisition_failed"


class Reason(StrEnum):
    OBSERVATION_INSUFFICIENT = "observation_insufficient"
    OPERATION_CONFIRMED = "operation_confirmed"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    INTEGRITY_VIOLATION = "integrity_violation"
    CAPACITY_EXHAUSTED = "capacity_exhausted"
    IDLE = "idle"
    PROGRESS_OBSERVED = "progress_observed"
    RETRY_SCHEDULED = "retry_scheduled"
    PROGRESS_NOT_OBSERVED = "progress_not_observed"
    UNEXPECTED_TERMINATION = "unexpected_termination"
    ADMISSION_HEADROOM = "admission_headroom"
    PHYSICAL_STORAGE_FULL = "physical_storage_full"
    COMMITMENT_UNCERTAIN = "commitment_uncertain"
    OPERATION_PENDING = "operation_pending"


class Restriction(StrEnum):
    EXISTING_WORK_ONLY = "existing_work_only"
    WAIT_FOR_RETRY = "wait_for_retry"


@dataclass(frozen=True, slots=True)
class Capability:
    """Static, reviewed labels. The subsystem label distinguishes local instances."""

    subsystem: str
    name: str

    def __post_init__(self) -> None:
        for label in (self.subsystem, self.name):
            if type(label) is not str or not fullmatch(r"[a-z][a-z0-9_-]{0,63}", label):
                raise ValueError("Use bounded, confidentiality-reviewed capability labels.")


@dataclass(frozen=True, slots=True)
class EvidenceWindow:
    """Monotonic lower bound of positive evidence and its inclusive age budget."""

    observed_at: float
    max_age: float

    def __post_init__(self) -> None:
        if not _finite(self.observed_at):
            raise ValueError("Require a finite source evidence time.")
        _duration(self.max_age)


@dataclass(frozen=True, slots=True)
class AssessmentResult:
    """A decision with safe, bounded evidence codes and no provider-owned references."""

    state: Availability
    reason: Reason
    restriction: Restriction | None = None
    gap: EvidenceGap | None = None
    evidence: EvidenceWindow | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if (
            type(self.state) is not Availability
            or type(self.reason) is not Reason
            or (self.restriction is not None and type(self.restriction) is not Restriction)
            or (self.gap is not None and type(self.gap) is not EvidenceGap)
            or (self.evidence is not None and type(self.evidence) is not EvidenceWindow)
        ):
            raise ValueError("Use declared assessment evidence codes.")
        if (self.state is Availability.DEGRADED) != (self.restriction is not None):
            raise ValueError("A restriction is required exactly when use is degraded.")
        if self.state is Availability.UNKNOWN and self.gap is None:
            raise ValueError("Unknown availability requires an evidence gap.")
        if self.state is Availability.AVAILABLE and self.gap is not None:
            raise ValueError("Available capability requires sufficient evidence.")

    @classmethod
    def unknown(cls, gap: EvidenceGap) -> AssessmentResult:
        return cls(Availability.UNKNOWN, Reason.OBSERVATION_INSUFFICIENT, gap=gap)


@dataclass(frozen=True, slots=True)
class CapabilityAssessment:
    """One result in the application's monotonic clock domain."""

    capability: Capability
    assessed_at: float
    acquired_at: float | None
    result: AssessmentResult


def _finite(value: float) -> bool:
    return type(value) in (int, float) and -float_info.max <= value <= float_info.max


def _duration(value: float) -> None:
    if not _finite(value) or value < 0:
        raise ValueError("Assessment durations must be finite nonnegative seconds.")


@dataclass(frozen=True, slots=True)
class ObservationTime:
    """Times of successful acquisition and evaluation in the same clock domain."""

    acquired_at: float
    assessed_at: float

    def freshness(self, observed_at: float | None, *, max_age: float) -> EvidenceGap | None:
        """Compare the underlying evidence time with the inclusive age limit."""
        _duration(max_age)
        if observed_at is None:
            return EvidenceGap.MISSING
        if not _finite(observed_at) or observed_at > self.acquired_at:
            return EvidenceGap.INVALID
        if self.assessed_at - observed_at > max_age:
            return EvidenceGap.STALE
        return None


class ObservationProvider[T](Protocol):
    """Return typed facts or a declared gap through bounded local acquisition.

    Use bounded handoffs without potentially indefinite external I/O. A Protocol
    cannot enforce this obligation. Observations carry no availability decision.
    """

    def observe(self) -> T | EvidenceGap: ...


class AssessmentCriteria[T](Protocol):
    """A watchdog-owned, deterministic interpretation of one capability's evidence."""

    def __call__(self, facts: T, time: ObservationTime, /) -> AssessmentResult: ...


class Watchdog:
    """Evaluate one declared capability on demand, without retaining results."""

    __slots__ = ("_clock",)

    def __init__(self, *, clock: Callable[[], float]) -> None:
        self._clock = clock

    def _now(self) -> float:
        now = self._clock()
        if not _finite(now):
            raise ValueError("Watchdog clock must provide finite monotonic times.")
        return float(now)

    def evaluate[T](
        self,
        capability: Capability,
        provider: ObservationProvider[T],
        criteria: AssessmentCriteria[T],
    ) -> CapabilityAssessment:
        """Pull once, then evaluate with the supplied capability criterion."""
        if type(capability) is not Capability:
            raise ValueError("An explicit watchdog capability is required.")
        facts, acquired_at = self._observe(provider)
        return self._interpret(capability, facts, acquired_at, criteria)

    def _observe[T](self, provider: ObservationProvider[T]) -> tuple[T | EvidenceGap, float | None]:
        """Capture one source for synchronous use or an autonomous observation group."""
        try:
            facts = provider.observe()
        except Exception:
            # Acquisition failure says nothing about the subsystem's condition.
            return EvidenceGap.ACQUISITION_FAILED, None
        return facts, self._now()

    def _interpret[T](
        self,
        capability: Capability,
        facts: T | EvidenceGap,
        acquired_at: float | None,
        criteria: AssessmentCriteria[T],
    ) -> CapabilityAssessment:
        """Preserve per-capability assessment time when sharing source acquisition."""
        assessed_at = self._now()
        if acquired_at is not None and assessed_at < acquired_at:
            raise ValueError("Watchdog clock moved backwards during evaluation.")
        if isinstance(facts, EvidenceGap):
            result = AssessmentResult.unknown(facts)
        else:
            assert acquired_at is not None
            result = criteria(facts, ObservationTime(acquired_at, assessed_at))
            if type(result) is not AssessmentResult:
                raise ValueError("Criterion must return a watchdog assessment result.")
        return CapabilityAssessment(capability, assessed_at, acquired_at, result)


class WorkerLifecycle(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    UNEXPECTED_TERMINATION = "unexpected_termination"


@dataclass(frozen=True, slots=True)
class WorkerProgress:
    """Facts about one progress obligation and its associated timing.

    None for pending_since means no work is outstanding. The retry deadline
    and progress time, if supplied, must apply to the same outstanding work.
    """

    observed_at: float | None
    lifecycle: WorkerLifecycle
    pending_since: float | None = None
    last_progress_at: float | None = None
    retry_at: float | None = None


@dataclass(frozen=True, slots=True)
class ProgressCriteria:
    """Assess service of eligible work when fresh lifecycle and work facts exist."""

    max_age: float
    max_progress_gap: float

    def __post_init__(self) -> None:
        _duration(self.max_age)
        _duration(self.max_progress_gap)

    def __call__(self, facts: WorkerProgress, time: ObservationTime, /) -> AssessmentResult:
        observed_at = facts.observed_at
        if observed_at is None:
            return AssessmentResult.unknown(EvidenceGap.MISSING)
        if gap := time.freshness(observed_at, max_age=self.max_age):
            return AssessmentResult.unknown(gap)
        if type(facts.lifecycle) is not WorkerLifecycle:
            return AssessmentResult.unknown(EvidenceGap.INVALID)
        if facts.lifecycle is WorkerLifecycle.UNEXPECTED_TERMINATION:
            return AssessmentResult(Availability.UNAVAILABLE, Reason.UNEXPECTED_TERMINATION)
        if facts.lifecycle is WorkerLifecycle.STOPPED:
            return AssessmentResult.unknown(EvidenceGap.MISSING)

        pending, progress, retry = facts.pending_since, facts.last_progress_at, facts.retry_at
        if any(
            value is not None and (not _finite(value) or value > observed_at)
            for value in (pending, progress)
        ) or (retry is not None and not _finite(retry)):
            return AssessmentResult.unknown(EvidenceGap.INVALID)
        if pending is None:
            if retry is not None:
                return AssessmentResult.unknown(EvidenceGap.CONFLICTING)
            return AssessmentResult(Availability.AVAILABLE, Reason.IDLE)
        if retry is not None:
            if retry < pending:
                return AssessmentResult.unknown(EvidenceGap.CONFLICTING)
            if time.assessed_at < retry:
                return AssessmentResult(
                    Availability.DEGRADED, Reason.RETRY_SCHEDULED, Restriction.WAIT_FOR_RETRY
                )

        eligible_since = pending if retry is None else retry
        if progress is not None and progress >= eligible_since:
            if time.assessed_at - progress <= self.max_progress_gap:
                return AssessmentResult(Availability.AVAILABLE, Reason.PROGRESS_OBSERVED)
            eligible_since = progress
        if time.assessed_at - eligible_since > self.max_progress_gap:
            return AssessmentResult(
                Availability.UNKNOWN, Reason.PROGRESS_NOT_OBSERVED, gap=EvidenceGap.MISSING
            )
        return AssessmentResult.unknown(EvidenceGap.MISSING)
