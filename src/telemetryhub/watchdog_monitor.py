"""Single-worker scheduling and independent publication around the W-A evaluator."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from sys import float_info
from threading import TIMEOUT_MAX, Condition, Lock, Thread, current_thread
from time import monotonic
from typing import Protocol

from telemetryhub.operational_logging import (
    OperationalLogger,
    Reliability,
    Severity,
    SubmissionOutcome,
)
from telemetryhub.watchdog import (
    AssessmentCriteria,
    AssessmentResult,
    Availability,
    Capability,
    CapabilityAssessment,
    EvidenceGap,
    ObservationProvider,
    ObservationTime,
    Reason,
    Watchdog,
)


class Lifecycle(StrEnum):
    NEW = "new"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


class ExecutionFailure(StrEnum):
    START = "start"
    CLOCK = "clock"
    WORKER = "worker"


_TERMINAL = (Lifecycle.STOPPED, Lifecycle.FAILED)
_CONSEQUENTIAL = (Reason.INTEGRITY_VIOLATION, Reason.UNEXPECTED_TERMINATION)
_MAX_REPORT_FAILURES = (1 << 32) - 1


def _seconds(value: float, *, limit: float = TIMEOUT_MAX) -> None:
    if type(value) not in (int, float) or not 0 <= value <= limit:
        raise ValueError("Require a finite supported nonnegative seconds budget.")


@dataclass(frozen=True, slots=True)
class WatchdogConfig:
    """Explicit non-secret, fixed delay between completed evaluation passes."""

    interval: float

    def __post_init__(self) -> None:
        _seconds(self.interval)
        if self.interval == 0:
            raise ValueError("Watchdog interval must be positive.")


@dataclass(frozen=True, slots=True)
class UnresolvedFailure:
    """Historical, scope-local failure evidence. It makes no current diagnosis."""

    reason: Reason
    last_confirmed_at: float


@dataclass(frozen=True, slots=True)
class MonitorRule[T]:
    """Bind W-A interpretation, publication age and optional proof of restoration.

    Recovery must explicitly verify the identified failure in this capability's
    scope, with evidence following the last confirmation of that failure.
    """

    capability: Capability
    criteria: AssessmentCriteria[T]
    max_assessment_age: float
    recovery: Callable[[T, ObservationTime, UnresolvedFailure], bool] | None = None

    def __post_init__(self) -> None:
        if type(self.capability) is not Capability:
            raise ValueError("Require a declared watchdog capability.")
        _seconds(self.max_assessment_age, limit=float_info.max)


@dataclass(frozen=True, slots=True)
class ObservationGroup[T]:
    """Explicitly share one bounded pull among criteria for the same typed facts."""

    provider: ObservationProvider[T]
    rules: tuple[MonitorRule[T], ...]

    def __post_init__(self) -> None:
        if (
            type(self.rules) is not tuple
            or not self.rules
            or any(type(rule) is not MonitorRule for rule in self.rules)
        ):
            raise ValueError("Require a nonempty tuple of monitor rules.")

    def _initial(self) -> tuple[CapabilityStatus, ...]:
        return tuple(
            CapabilityStatus(rule.capability, rule.max_assessment_age) for rule in self.rules
        )

    def _evaluate(self, monitor: AutonomousWatchdog, start: int) -> None:
        facts, acquired_at = monitor._evaluator._observe(self.provider)
        for index, rule in enumerate(self.rules, start):
            if monitor._stopping():
                break
            monitor._assess(index, rule, facts, acquired_at)


class _ObservationGroup(Protocol):
    """Composition boundary for groups with different source types."""

    def _initial(self) -> tuple[CapabilityStatus, ...]: ...

    def _evaluate(self, monitor: AutonomousWatchdog, start: int) -> None: ...


@dataclass(frozen=True, slots=True)
class CapabilityStatus:
    capability: Capability
    max_assessment_age: float
    assessment: CapabilityAssessment | None = None
    unresolved: tuple[UnresolvedFailure, ...] = ()
    assessment_failed: bool = False


@dataclass(frozen=True, slots=True)
class WatchdogSnapshot:
    """Coherent publication of individually timed, potentially sequential samples."""

    lifecycle: Lifecycle
    generation: int
    capabilities: tuple[CapabilityStatus, ...]
    execution_failure: ExecutionFailure | None = None
    reporting_failures: int = 0

    def is_current(self, capability: Capability, *, now: float) -> bool:
        """Check assessment recency and lifecycle, independently of its conclusion.

        Use a fresh snapshot and a consumer clock in the same monotonic domain.
        Still inspect the actual assessment, its evidence gap and retained faults.
        """
        if (
            self.lifecycle is not Lifecycle.RUNNING
            or type(now) not in (int, float)
            or not (-float_info.max <= now <= float_info.max)
        ):
            return False
        for entry in self.capabilities:
            if entry.capability == capability and entry.assessment is not None:
                return 0 <= now - entry.assessment.assessed_at <= entry.max_assessment_age
        return False

    def supports_normal_use(self, capability: Capability, *, now: float | None) -> bool:
        """Check evidence in a fresh view using a trustworthy same-domain monotonic time.

        This is evidence for the capability's declared conditions. It neither
        authorizes an operation nor guarantees its result. The view can become
        obsolete before use. Consumers own routing and operation failure handling.
        Missing publication or source freshness information fails closed.
        """
        if (
            now is None
            or self.execution_failure is not None
            or not self.is_current(capability, now=now)
        ):
            return False
        for entry in self.capabilities:
            if entry.capability != capability:
                continue
            assessment = entry.assessment
            if (
                assessment is None
                or assessment.capability != capability
                or assessment.acquired_at is None
                or entry.unresolved
                or entry.assessment_failed
            ):
                return False
            result = assessment.result
            evidence = result.evidence
            return (
                result.state is Availability.AVAILABLE
                and result.restriction is None
                and result.gap is None
                and evidence is not None
                and evidence.observed_at <= assessment.acquired_at <= assessment.assessed_at
                and 0 <= now - evidence.observed_at <= evidence.max_age
            )
        return False


@dataclass(frozen=True, slots=True)
class ChangeResult:
    """A generation comparison and the latest state, including terminal state."""

    snapshot: WatchdogSnapshot
    changed: bool


@dataclass(frozen=True, slots=True)
class TerminationResult:
    """Actual thread termination and any observed execution failure."""

    terminated: bool
    failed: bool


class _ClockFailure(RuntimeError):
    pass


def _meaning(status: CapabilityStatus) -> tuple[object, ...]:
    assessment = status.assessment
    result = assessment.result if assessment is not None else None
    if result is not None and result.state is Availability.AVAILABLE:
        # Successful progress and healthy idle need no separate wakeups.
        result = Availability.AVAILABLE
    return (result, tuple(item.reason for item in status.unresolved), status.assessment_failed)


class AutonomousWatchdog:
    """One single-use worker for a fixed set of explicitly composed capability groups.

    The condition owns lifecycle, thread reference and immutable latest state.
    The worker alone evaluates and evolves capability and diagnostic evidence.
    All injected calls and joins execute outside the condition.
    """

    def __init__(
        self,
        *,
        config: WatchdogConfig,
        groups: tuple[_ObservationGroup, ...],
        clock: Callable[[], float],
        logger: OperationalLogger | None = None,
    ) -> None:
        if (
            type(config) is not WatchdogConfig
            or type(groups) is not tuple
            or not groups
            or any(type(group) is not ObservationGroup for group in groups)
        ):
            raise ValueError(
                "Require an explicit config and a nonempty tuple of observation groups."
            )
        entries: list[CapabilityStatus] = []
        offsets: list[tuple[int, _ObservationGroup]] = []
        for group in groups:
            offsets.append((len(entries), group))
            entries.extend(group._initial())
        if len({entry.capability for entry in entries}) != len(entries):
            raise ValueError("A capability can be monitored only once per watchdog.")
        self._config = config
        self._groups = tuple(offsets)
        self._clock = clock
        self._last_time: float | None = None  # worker-only clock validation
        self._evaluator = Watchdog(clock=self._now)
        self._logger = logger
        self._condition = Condition(Lock())
        self._thread: Thread | None = None
        self._latest = WatchdogSnapshot(Lifecycle.NEW, 0, tuple(entries))

    def _lifecycle(self, state: Lifecycle, failure: ExecutionFailure | None = None) -> None:
        """Caller holds the condition. Every lifecycle change is meaningful."""
        self._latest = replace(
            self._latest,
            lifecycle=state,
            execution_failure=failure,
            generation=self._latest.generation + 1,
        )
        self._condition.notify_all()

    def start(self) -> bool:
        """Decide startup once. False means no worker started on this call."""
        with self._condition:
            if self._latest.lifecycle is not Lifecycle.NEW:
                return False
            try:
                thread = Thread(target=self._run, name="telemetry-watchdog", daemon=False)
                thread.start()
            except RuntimeError:
                self._lifecycle(Lifecycle.FAILED, ExecutionFailure.START)
                return False
            self._thread = thread
            self._lifecycle(Lifecycle.RUNNING)
            return True

    def request_stop(self) -> None:
        """Wake idle execution and prevent further work after the worker sees stop."""
        with self._condition:
            if self._latest.lifecycle is Lifecycle.NEW:
                self._lifecycle(Lifecycle.STOPPED)
            elif self._latest.lifecycle is Lifecycle.RUNNING:
                self._lifecycle(Lifecycle.STOPPING)

    def wait_terminated(self, timeout: float) -> TerminationResult:
        """Use real monotonic elapsed time, independent of the injected clock."""
        _seconds(timeout)
        deadline = monotonic() + timeout
        with self._condition:
            thread = self._thread
        if thread is not None and thread is not current_thread():
            thread.join(min(timeout, max(0, deadline - monotonic())))
        with self._condition:
            # Startup may have won the lock since the initial read.
            thread = self._thread
            lifecycle = self._latest.lifecycle
            terminated = lifecycle in _TERMINAL and (thread is None or not thread.is_alive())
            return TerminationResult(terminated, lifecycle is Lifecycle.FAILED)

    def state(self) -> WatchdogSnapshot:
        with self._condition:
            return self._latest

    def wait_for_change(self, generation: int, timeout: float) -> ChangeResult:
        """Return for a later generation, terminal execution or one finite timeout."""
        _seconds(timeout)
        if type(generation) is not int or generation < 0:
            raise ValueError("Generation must be a nonnegative integer.")
        deadline = monotonic() + timeout
        with self._condition:
            self._condition.wait_for(
                lambda: self._latest.generation > generation or self._latest.lifecycle in _TERMINAL,
                timeout=min(timeout, max(0, deadline - monotonic())),
            )
            return ChangeResult(self._latest, self._latest.generation > generation)

    def _stopping(self) -> bool:
        return self.state().lifecycle is not Lifecycle.RUNNING

    def _now(self) -> float:
        try:
            now = self._clock()
        except Exception:
            raise _ClockFailure from None
        if (
            type(now) not in (int, float)
            or not -float_info.max <= now <= float_info.max
            or (self._last_time is not None and now < self._last_time)
        ):
            raise _ClockFailure
        self._last_time = float(now)
        return self._last_time

    def _run(self) -> None:
        failure = ExecutionFailure.WORKER
        try:
            # Synchronize with start before observing resources or the clock.
            while not self._stopping():
                self._now()
                for start, group in self._groups:
                    if self._stopping():
                        break
                    group._evaluate(self, start)
                if not self._stopping():
                    self._pause()
            failure = None
        except _ClockFailure:
            failure = ExecutionFailure.CLOCK
        except Exception:
            # All expected collaborator exceptions are isolated closer to the call.
            failure = ExecutionFailure.WORKER
        finally:
            with self._condition:
                self._lifecycle(Lifecycle.FAILED if failure else Lifecycle.STOPPED, failure)
        # A BaseException transfers control past this point after finally.
        if failure is not None:
            self._report("execution_failed", Severity.ERROR, Reliability.IMPORTANT, failure=failure)

    def _pause(self) -> None:
        completed_at = self._now()
        remaining = self._config.interval
        while remaining > 0:
            with self._condition:
                if self._condition.wait_for(
                    lambda: self._latest.lifecycle is not Lifecycle.RUNNING, timeout=remaining
                ):
                    return
            remaining = self._config.interval - (self._now() - completed_at)

    def _assess[T](
        self, index: int, rule: MonitorRule[T], facts: T | EvidenceGap, acquired_at: float | None
    ) -> None:
        previous = self.state().capabilities[index]
        unresolved = previous.unresolved
        failed = False

        def interpret(source: T, time: ObservationTime) -> AssessmentResult:
            nonlocal unresolved, failed
            try:
                result = rule.criteria(source, time)
                if type(result) is not AssessmentResult:
                    raise ValueError("Criterion must return a watchdog assessment result.")
                if result.state is Availability.AVAILABLE and rule.recovery is not None:
                    remaining = []
                    for item in unresolved:
                        resolved = rule.recovery(source, time, item)
                        if type(resolved) is not bool:
                            raise ValueError("Recovery proof must return a boolean.")
                        if not resolved:
                            remaining.append(item)
                    unresolved = tuple(remaining)
                return result
            except Exception:
                failed = True
                return AssessmentResult.unknown(EvidenceGap.INVALID)

        assessment = self._evaluator._interpret(rule.capability, facts, acquired_at, interpret)
        result = assessment.result
        if result.state is Availability.UNAVAILABLE and result.reason in _CONSEQUENTIAL:
            failure = UnresolvedFailure(result.reason, assessment.assessed_at)
            # Fixed reason order. Repeated evidence updates only its last confirmation.
            by_reason = {item.reason: item for item in unresolved}
            by_reason[failure.reason] = failure
            unresolved = tuple(
                by_reason[reason] for reason in _CONSEQUENTIAL if reason in by_reason
            )
        latest = replace(
            previous, assessment=assessment, unresolved=unresolved, assessment_failed=failed
        )
        changed = _meaning(latest) != _meaning(previous)
        with self._condition:
            view = self._latest
            entries = view.capabilities
            self._latest = replace(
                view,
                capabilities=entries[:index] + (latest,) + entries[index + 1 :],
                generation=view.generation + int(changed),
            )
            if changed:
                self._condition.notify_all()
        if changed and not self._stopping():
            self._report_transition(previous, latest, result)

    def _report_transition(
        self, previous: CapabilityStatus, latest: CapabilityStatus, result: AssessmentResult
    ) -> None:
        prior_faults = {item.reason for item in previous.unresolved}
        faults = {item.reason for item in latest.unresolved}
        if faults - prior_faults:
            event, severity, reliability = (
                "consequential_failure",
                Severity.ERROR,
                Reliability.IMPORTANT,
            )
        elif prior_faults - faults:
            event, severity, reliability = "recovery_evidence", Severity.INFO, Reliability.ROUTINE
        elif result.state is Availability.UNAVAILABLE:
            event, severity, reliability = (
                "capability_unavailable",
                Severity.ERROR,
                Reliability.ROUTINE,
            )
        elif result.state is Availability.DEGRADED:
            event, severity, reliability = (
                "capability_degraded",
                Severity.WARNING,
                Reliability.ROUTINE,
            )
        elif latest.assessment_failed:
            event, severity, reliability = (
                "assessment_failed",
                Severity.WARNING,
                Reliability.ROUTINE,
            )
        elif result.gap is EvidenceGap.ACQUISITION_FAILED:
            event, severity, reliability = (
                "acquisition_failed",
                Severity.WARNING,
                Reliability.ROUTINE,
            )
        else:
            return
        self._report(event, severity, reliability, entry=latest)

    def _report(
        self,
        event: str,
        severity: Severity,
        reliability: Reliability,
        *,
        entry: CapabilityStatus | None = None,
        failure: ExecutionFailure | None = None,
    ) -> None:
        if self._logger is None:
            return
        context: dict[str, str] = {}
        if entry is not None:
            context.update(subsystem=entry.capability.subsystem, capability=entry.capability.name)
            if entry.assessment is not None:
                context["reason"] = entry.assessment.result.reason.value
        if failure is not None:
            context["failure"] = failure.value
        try:
            receipt = self._logger.submit(
                severity,
                reliability=reliability,
                event=f"watchdog.{event}",
                component="watchdog",
                message="Watchdog operational transition.",
                context=context,
            )
            if receipt.outcome is SubmissionOutcome.ACCEPTED:
                return
        except Exception:
            pass  # No recursive report and no retention of exception details.
        with self._condition:
            self._latest = replace(
                self._latest,
                reporting_failures=min(_MAX_REPORT_FAILURES, self._latest.reporting_failures + 1),
            )
