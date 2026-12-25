"""Owner-local timing and eligibility state for the existing delivery worker."""

from collections.abc import Callable
from dataclasses import dataclass, field
from math import inf, nextafter
from sys import float_info

from telemetryhub.config import DiagnosticDeliveryConfig, DiagnosticRetryConfig
from telemetryhub.diagnostic_journal import JournalFailure
from telemetryhub.infrastructure.diagnostic_delivery import DeliveryState, Metric
from telemetryhub.operational_logging import Reliability

_JOURNAL_UNSAFE = frozenset(
    {
        JournalFailure.STRUCTURAL,
        JournalFailure.INCOMPATIBLE,
        JournalFailure.IDENTITY,
        JournalFailure.MISSING,
    }
)


def deadline_after(now: float, seconds: float) -> float:
    """Keep finite absolute deadlines even for unusually large configured durations."""
    minimum = nextafter(now, inf) if seconds > 0 else now
    return min(float_info.max, max(minimum, now + seconds))


@dataclass(slots=True)
class _Backoff:
    config: DiagnosticRetryConfig
    randomness: Callable[[], float]
    base: float = 0
    due: float | None = None

    def fail(self, now: float) -> None:
        if self.due is not None and self.due > now:
            return
        maximum = self.config.maximum
        self.base = min(maximum, self.base * 2) if self.base else self.config.initial
        sample = min(1.0, max(0.0, self.randomness()))
        delay = self.base + min(maximum - self.base, sample * self.config.jitter)
        self.due = deadline_after(now, delay)

    def reset(self) -> None:
        self.base = 0
        self.due = None


@dataclass(frozen=True, slots=True)
class ScheduleState:
    """Last published retry eligibility and safe sticky degradation observations."""

    journal_retry_at: float | None
    destination_retry_at: float | None
    pacing_until: float
    capacity_waiting: bool
    journal_degraded: str | None
    destination_degraded: bool
    journal_unsafe: bool = False
    journal_reopen_required: bool = False


@dataclass(slots=True)
class DeliverySchedule:
    """Small coordinator-owned policy. It acquires no resources and performs no I/O."""

    config: DiagnosticDeliveryConfig
    journal: _Backoff
    destination: _Backoff
    important_streak: int = 0
    pacing_until: float = 0
    important_ready: bool = True
    capacity_waiting: bool = False
    journal_degraded: str | None = None
    destination_degraded: bool = False
    journal_unsafe: bool = False
    reopen_needed: bool = False
    retrying: set[str] = field(default_factory=set)
    blocked: set[str] = field(default_factory=set)

    @classmethod
    def create(
        cls, config: DiagnosticDeliveryConfig, randomness: Callable[[], float]
    ) -> DeliverySchedule:
        return cls(
            config,
            _Backoff(config.journal_retry, randomness),
            _Backoff(config.destination_retry, randomness),
        )

    def state(self) -> ScheduleState:
        return ScheduleState(
            self.journal.due,
            self.destination.due,
            self.pacing_until,
            self.capacity_waiting,
            self.journal_degraded,
            self.destination_degraded,
            self.journal_unsafe,
            self.reopen_needed,
        )

    def eligible(self, operation: str, *, retry_due: bool) -> bool:
        return (
            not self.journal_unsafe
            and not self.reopen_needed
            and operation not in self.blocked
            and (operation not in self.retrying or retry_due)
        )

    def journal_recovered(self, operation: str) -> None:
        self.retrying.discard(operation)
        if not self.retrying:
            self.journal.reset()

    def journal_failed(self, operation: str, category: str, now: float) -> None:
        if category in (
            JournalFailure.UNAVAILABLE,
            JournalFailure.STORAGE_FULL,
            JournalFailure.UNCERTAIN,
        ):
            self.retrying.add(operation)
            self.journal.fail(now)
            self.reopen_needed |= category == JournalFailure.UNCERTAIN
        else:
            self.blocked.add(operation)
            self.journal_recovered(operation)
            if not self.journal_unsafe:
                self.journal_degraded = category
            self.journal_unsafe |= category in _JOURNAL_UNSAFE or operation == "reopen"

    def dispatched(self, reliability: Reliability, now: float) -> None:
        self.pacing_until = deadline_after(now, self.config.dispatch_interval)
        self.important_streak = (
            min(self.config.important_weight, self.important_streak + 1)
            if reliability is Reliability.IMPORTANT
            else 0
        )

    def applied(self, before: DeliveryState, after: DeliveryState, now: float) -> None:
        if after.counts[Metric.CONFLICT] > before.counts[Metric.CONFLICT]:
            self.destination_degraded = True
            self.destination.reset()
        elif after.issues:
            self.destination.fail(now)
        elif after.counts[Metric.DOWNSTREAM_CONFIRMED] > before.counts[Metric.DOWNSTREAM_CONFIRMED]:
            self.destination.reset()
