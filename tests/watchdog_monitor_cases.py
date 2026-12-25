"""Controlled W-B scenarios. Run only under the existing process supervisor."""

import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, dataclass, replace
from queue import Empty, Queue
from threading import Barrier, Condition, Event, Lock, Thread, current_thread
from threading import enumerate as threads
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from test_support.scope import run_scenario, set_stage

from telemetryhub.operational_logging import (
    JSONValue,
    Reliability,
    Severity,
    SubmissionOutcome,
    SubmissionReceipt,
)
from telemetryhub.watchdog import (
    AssessmentResult,
    Availability,
    Capability,
    EvidenceGap,
    ObservationTime,
    Reason,
    Restriction,
)
from telemetryhub.watchdog_monitor import (
    AutonomousWatchdog,
    CapabilityStatus,
    ChangeResult,
    ExecutionFailure,
    Lifecycle,
    MonitorRule,
    ObservationGroup,
    UnresolvedFailure,
    WatchdogConfig,
    WatchdogSnapshot,
)

PRIMARY = Capability("synthetic", "authoritative")
LOCAL = Capability("synthetic", "local")
BOUND = 3.0


class AdjustableClock:
    def __init__(self) -> None:
        self._lock = Lock()
        self._offset = 0.0
        self._failed = False
        self.failed_calls = 0
        self.calls = 0

    def __call__(self) -> float:
        with self._lock:
            self.calls += 1
            if self._failed:
                self.failed_calls += 1
                raise ValueError("synthetic-private-clock")
            return monotonic() + self._offset

    def configure(self, *, failed: bool = False, offset: float = 0) -> None:
        with self._lock:
            self._failed = failed
            self._offset = offset


@dataclass(frozen=True)
class Facts:
    source_at: float | None
    verified: bool = True
    integrity_fault: bool = False
    terminated: bool = False
    refused: bool = False
    restriction: Restriction | None = None
    recovered: frozenset[Reason] = frozenset()
    broken_criterion: bool = False
    broken_recovery: bool = False
    process_control: bool = False


def primary(facts: Facts, time: ObservationTime) -> AssessmentResult:
    if facts.process_control:
        raise SystemExit(17)
    if facts.broken_criterion:
        raise ValueError("synthetic-private-criterion")
    if gap := time.freshness(facts.source_at, max_age=1):
        return AssessmentResult.unknown(gap)
    if facts.integrity_fault:
        return AssessmentResult(Availability.UNAVAILABLE, Reason.INTEGRITY_VIOLATION)
    if facts.terminated:
        return AssessmentResult(Availability.UNAVAILABLE, Reason.UNEXPECTED_TERMINATION)
    if facts.refused:
        return AssessmentResult(Availability.UNAVAILABLE, Reason.DEPENDENCY_UNAVAILABLE)
    if facts.restriction is not None:
        return AssessmentResult(Availability.DEGRADED, Reason.CAPACITY_EXHAUSTED, facts.restriction)
    if facts.verified:
        return AssessmentResult(Availability.AVAILABLE, Reason.OPERATION_CONFIRMED)
    return AssessmentResult.unknown(EvidenceGap.MISSING)


def local(facts: Facts, time: ObservationTime) -> AssessmentResult:
    if gap := time.freshness(facts.source_at, max_age=1):
        return AssessmentResult.unknown(gap)
    return AssessmentResult(Availability.AVAILABLE, Reason.OPERATION_CONFIRMED)


def recovered(facts: Facts, _: ObservationTime, fault: UnresolvedFailure) -> bool:
    if facts.broken_recovery:
        raise ValueError("synthetic-private-recovery")
    return (
        fault.reason in facts.recovered
        and facts.source_at is not None
        and facts.source_at > fault.last_confirmed_at
    )


class Feed:
    """An epoch rendezvous and controllable blocking provider."""

    def __init__(self) -> None:
        self.entered: Queue[tuple[Thread, float]] = Queue()
        self.samples: Queue[Facts | EvidenceGap | Exception] = Queue()

    def observe(self) -> Facts | EvidenceGap:
        self.entered.put((current_thread(), monotonic()))
        facts = self.samples.get()
        if isinstance(facts, Exception):
            raise facts
        return facts

    def enter(self) -> tuple[Thread, float]:
        return self.entered.get(timeout=BOUND)

    def next(self, facts: Facts | EvidenceGap | Exception) -> None:
        self.samples.put(facts)
        self.enter()


class Recorder:
    def __init__(self, before: Callable[[], None] | None = None) -> None:
        self.records: Queue[tuple[str, Severity, Reliability, Mapping[str, JSONValue]]] = Queue()
        self.before = before
        self.outcomes: Queue[SubmissionOutcome | Exception] = Queue()

    def submit(
        self,
        severity: Severity,
        *,
        reliability: Reliability,
        event: str,
        component: str,
        message: str,
        context: Mapping[str, JSONValue] | None = None,
        request_confirmation: bool = False,
        **_: object,
    ) -> SubmissionReceipt:
        assert component == "watchdog" and message and not request_confirmation
        self.records.put((event, severity, reliability, context or {}))
        if self.before is not None:
            self.before()
        try:
            outcome = self.outcomes.get_nowait()
        except Empty:
            outcome = SubmissionOutcome.ACCEPTED
        if isinstance(outcome, Exception):
            raise outcome
        return SubmissionReceipt(
            outcome, uuid4() if outcome is SubmissionOutcome.ACCEPTED else None
        )

    def drain(self) -> list[tuple[str, Severity, Reliability]]:
        results = []
        while not self.records.empty():
            event, severity, reliability, context = self.records.get_nowait()
            assert "synthetic-private" not in repr(context)
            results.append((event, severity, reliability))
        return results


def make(
    feed: Feed,
    clock: AdjustableClock,
    *,
    interval: float = 0.01,
    age: float = 0.5,
    logger: Recorder | None = None,
) -> AutonomousWatchdog:
    return AutonomousWatchdog(
        config=WatchdogConfig(interval),
        groups=(
            ObservationGroup(
                feed,
                (
                    MonitorRule(PRIMARY, primary, age, recovered),
                    MonitorRule(LOCAL, local, age),
                ),
            ),
        ),
        clock=clock,
        logger=logger,
    )


@contextmanager
def running(monitor: AutonomousWatchdog, feed: Feed) -> Iterator[None]:
    assert monitor.start()
    try:
        feed.enter()
        yield
    finally:
        monitor.request_stop()
        feed.samples.put(EvidenceGap.MISSING)
        assert monitor.wait_terminated(BOUND).terminated


def entry(watchdog: AutonomousWatchdog, capability: Capability = PRIMARY) -> CapabilityStatus:
    return next(item for item in watchdog.state().capabilities if item.capability == capability)


def assessment(watchdog: AutonomousWatchdog, capability: Capability = PRIMARY) -> AssessmentResult:
    observed = entry(watchdog, capability).assessment
    assert observed is not None
    return observed.result


def wb01_unresolved() -> None:
    feed, clock = Feed(), AdjustableClock()
    monitor = make(feed, clock)
    with running(monitor, feed):
        feed.next(Facts(clock(), integrity_fault=True))
        initial = entry(monitor).unresolved
        assert len(initial) == 1 and initial[0].reason is Reason.INTEGRITY_VIOLATION
        for facts in (
            RuntimeError("synthetic-private-provider"),
            Facts(clock() - 2),
            EvidenceGap.MISSING,
        ):
            feed.next(facts)
            assert assessment(monitor).state is Availability.UNKNOWN
            assert entry(monitor).unresolved == initial
        feed.next(Facts(clock()))
        assert assessment(monitor).state is Availability.AVAILABLE
        assert assessment(monitor, LOCAL).state is Availability.AVAILABLE
        assert entry(monitor).unresolved == initial and not entry(monitor, LOCAL).unresolved
        for _ in range(4):
            feed.next(Facts(clock(), integrity_fault=True))
        latest_integrity = entry(monitor).unresolved
        assert len(latest_integrity) == 1
        assert latest_integrity[0].last_confirmed_at > initial[0].last_confirmed_at
        feed.next(Facts(clock(), terminated=True))
        assert len(entry(monitor).unresolved) == 2
        feed.next(
            Facts(
                latest_integrity[0].last_confirmed_at - 0.01,
                recovered=frozenset({Reason.INTEGRITY_VIOLATION}),
            )
        )
        assert len(entry(monitor).unresolved) == 2
        feed.next(Facts(clock(), recovered=frozenset({Reason.INTEGRITY_VIOLATION})))
        assert [item.reason for item in entry(monitor).unresolved] == [
            Reason.UNEXPECTED_TERMINATION
        ]
        feed.next(Facts(clock(), recovered=frozenset({Reason.UNEXPECTED_TERMINATION})))
        assert entry(monitor).unresolved == ()
    set_stage("verified", retained_max=2, scoped_recovery=True)


def wb02_execution_failure() -> None:
    feed, clock = Feed(), AdjustableClock()
    monitor = make(feed, clock)
    with running(monitor, feed):
        feed.next(Facts(clock(), integrity_fault=True))
        retained = entry(monitor).unresolved
        feed.next(RuntimeError("synthetic-private-provider"))
        assert assessment(monitor).gap is EvidenceGap.ACQUISITION_FAILED
        assert not entry(monitor).assessment_failed
        feed.next(Facts(clock(), broken_criterion=True))
        assert entry(monitor).assessment_failed
        assert assessment(monitor).gap is EvidenceGap.INVALID
        assert assessment(monitor, LOCAL).state is Availability.AVAILABLE
        assert entry(monitor).unresolved == retained
        feed.next(Facts(clock(), broken_recovery=True))
        assert entry(monitor).assessment_failed and entry(monitor).unresolved == retained
        before = monitor.state()
        clock.configure(failed=True)
        feed.samples.put(EvidenceGap.MISSING)
        change = monitor.wait_for_change(before.generation, BOUND)
        assert change.changed and change.snapshot.lifecycle is Lifecycle.FAILED
        assert change.snapshot.execution_failure is ExecutionFailure.CLOCK
        assert change.snapshot.capabilities == before.capabilities
        assert monitor.wait_terminated(BOUND).failed
        assert clock.failed_calls == 1
        assert "synthetic-private" not in repr(change.snapshot)
    set_stage("verified", safe_fault_code=True, failed_clock_calls=clock.failed_calls)


def wb03_worker_ownership() -> None:
    feed, clock = Feed(), AdjustableClock()
    baseline = set(threads())
    monitor = make(feed, clock)
    assert clock.calls == 0 and feed.entered.empty() and set(threads()) == baseline
    assert monitor.state().lifecycle is Lifecycle.NEW
    gate = Barrier(4, timeout=BOUND)
    answers: Queue[bool | Exception] = Queue()

    def start() -> None:
        gate.wait()
        try:
            answers.put(monitor.start())
        except Exception as exc:
            answers.put(exc)

    callers = [Thread(target=start) for _ in range(3)]
    for caller in callers:
        caller.start()
    gate.wait()
    try:
        outcomes = [answers.get(timeout=BOUND) for _ in callers]
        for outcome in outcomes:
            if isinstance(outcome, Exception):
                raise outcome
        assert outcomes.count(True) == 1 and outcomes.count(False) == 2
        worker, _ = feed.enter()
        assert not monitor.start()
        assert set(threads()) - baseline - set(callers) == {worker}
        feed.samples.put(Facts(clock()))
        assert feed.enter()[0] is worker
    finally:
        for caller in callers:
            caller.join(BOUND)
        if monitor.state().lifecycle is not Lifecycle.NEW:
            monitor.request_stop()
            feed.samples.put(EvidenceGap.MISSING)
            assert monitor.wait_terminated(BOUND).terminated
    set_stage("verified", started=1, concurrent_start_attempts=3)


def wb04_periodic() -> None:
    feed, clock = Feed(), AdjustableClock()
    interval = 0.08
    monitor = make(feed, clock, interval=interval)
    with running(monitor, feed):
        assert feed.entered.empty()
        # Keep the provider busy for many injected intervals without sleeping.
        clock.configure(offset=20)
        completed_after = monotonic()
        feed.samples.put(Facts(clock()))
        worker, next_start = feed.enter()
        assert next_start - completed_after >= interval * 0.9
        calls = clock.calls
        feed.samples.put(Facts(clock()))
        next_worker, after = feed.enter()
        assert next_worker is worker and after - next_start >= interval * 0.9
        assert clock.calls - calls < 40
    set_stage("verified", worker=worker.name, next_delay=round(next_start - completed_after, 4))


def wb05_immutable_publication() -> None:
    feed, clock = Feed(), AdjustableClock()
    entered, release = Event(), Event()

    def criterion(facts: Facts, time: ObservationTime) -> AssessmentResult:
        assert monitor.state().lifecycle is Lifecycle.RUNNING
        if facts.refused:
            entered.set()
            release.wait()
        return primary(facts, time)

    monitor = AutonomousWatchdog(
        config=WatchdogConfig(0.01),
        groups=(ObservationGroup(feed, (MonitorRule(PRIMARY, criterion, 0.5),)),),
        clock=clock,
    )
    with running(monitor, feed):
        feed.next(Facts(clock()))
        previous = monitor.state()
        assert isinstance(previous.capabilities, tuple)
        for target, field in ((previous, "generation"), (previous.capabilities[0], "assessment")):
            try:
                setattr(target, field, None)
            except FrozenInstanceError:
                pass
            else:
                raise AssertionError("Mutable watchdog publication")
        assert monitor.state() is previous  # provider for the next epoch is blocked
        try:
            feed.samples.put(Facts(clock(), refused=True))
            assert entered.wait(BOUND)
            assert monitor.state() is previous
        finally:
            release.set()
        feed.enter()
        assert previous.capabilities[0].assessment is not None
        assert previous.capabilities[0].assessment.result.state is Availability.AVAILABLE
        assert assessment(monitor).state is Availability.UNAVAILABLE
    set_stage("verified", immutable=True, read_during_provider=True, read_during_criterion=True)


def wb06_freshness() -> None:
    feed, clock = Feed(), AdjustableClock()
    monitor = make(feed, clock)
    with running(monitor, feed):
        first_time = clock()
        feed.next(Facts(first_time))
        first = entry(monitor).assessment
        assert first is not None and first.acquired_at is not None
        assert first_time <= first.acquired_at <= first.assessed_at
        assert monitor.state().is_current(PRIMARY, now=first.assessed_at + 0.5)
        assert not monitor.state().is_current(PRIMARY, now=first.assessed_at + 0.5001)
        feed.next(Facts(clock()))
        second = entry(monitor).assessment
        assert second is not None and second.assessed_at > first.assessed_at
        clock.configure(offset=2)
        assert not monitor.state().is_current(PRIMARY, now=clock())  # blocked on next epoch
        feed.next(Facts(first_time))
        stale = entry(monitor).assessment
        assert stale is not None and stale.acquired_at is not None
        assert stale.acquired_at > second.assessed_at and stale.result.gap is EvidenceGap.STALE
        feed.next(Facts(clock()))
        assert monitor.state().is_current(PRIMARY, now=clock())
    assert not monitor.state().is_current(PRIMARY, now=clock())
    set_stage("verified", inclusive_age=True, stopped_is_historical=True)


def wb07_generation() -> None:
    feed, clock = Feed(), AdjustableClock()
    monitor = make(feed, clock)
    with running(monitor, feed):
        feed.next(Facts(clock()))
        original = monitor.state()
        feed.next(Facts(clock()))
        refreshed = monitor.state()
        assert refreshed.generation == original.generation
        assert refreshed.capabilities != original.capabilities
        for facts in (
            Facts(clock(), restriction=Restriction.WAIT_FOR_RETRY),
            Facts(clock(), restriction=Restriction.EXISTING_WORK_ONLY),
            Facts(clock(), integrity_fault=True),
            Facts(clock(), verified=False),
            Facts(clock(), recovered=frozenset({Reason.INTEGRITY_VIOLATION})),
        ):
            previous = monitor.state().generation
            # Replace time after the previous round so recovery is truly later.
            feed.next(replace(facts, source_at=clock()))
            assert monitor.state().generation > previous
        assert not entry(monitor).unresolved
    assert monitor.state().generation > original.generation
    set_stage("verified", refresh_kept_generation=refreshed.generation)


class ObservedCondition(Condition):
    def __init__(self) -> None:
        super().__init__()
        self.waiting: Queue[str] = Queue()

    def wait(self, timeout: float | None = None) -> bool:
        if current_thread().name.startswith("consumer"):
            self.waiting.put(current_thread().name)
        return super().wait(timeout)


def wb08_notification_races() -> None:
    feed, clock = Feed(), AdjustableClock()
    monitor = make(feed, clock)
    observed = ObservedCondition()
    monitor._condition = observed
    with running(monitor, feed):
        initial = monitor.state().generation
        feed.next(Facts(clock()))
        feed.next(Facts(clock(), refused=True))
        already = monitor.wait_for_change(initial, 0)
        assert already.changed and already.snapshot == monitor.state()
        results: Queue[ChangeResult] = Queue()
        generation = already.snapshot.generation

        def consume() -> None:
            results.put(monitor.wait_for_change(generation, BOUND))

        readers = [Thread(name=f"consumer-{i}", target=consume) for i in range(2)]
        for reader in readers:
            reader.start()
        assert len({observed.waiting.get(timeout=BOUND), observed.waiting.get(timeout=BOUND)}) == 2
        with observed:
            observed.notify_all()
        assert len({observed.waiting.get(timeout=BOUND), observed.waiting.get(timeout=BOUND)}) == 2
        assert results.empty()
        feed.next(Facts(clock()))
        for reader in readers:
            reader.join(BOUND)
            assert not reader.is_alive()
        for _ in readers:
            result = results.get_nowait()
            assert result.changed and result.snapshot.generation > generation
        now = monitor.state().generation
        started = monotonic()
        assert not monitor.wait_for_change(now, 0.03).changed
        assert 0.02 <= monotonic() - started < BOUND
        terminal_reader = Thread(
            name="consumer-stop", target=lambda: results.put(monitor.wait_for_change(now, BOUND))
        )
        terminal_reader.start()
        assert observed.waiting.get(timeout=BOUND) == "consumer-stop"
        monitor.request_stop()
        assert results.get(timeout=BOUND).snapshot.lifecycle is Lifecycle.STOPPING
        terminal_reader.join(BOUND)
        assert not terminal_reader.is_alive()
    stopped = monitor.state()
    assert monitor.wait_for_change(stopped.generation, BOUND).snapshot is stopped

    failure_feed, failure_clock = Feed(), AdjustableClock()
    failing = make(failure_feed, failure_clock)
    failing._condition = observed
    with running(failing, failure_feed):
        generation = failing.state().generation
        reader = Thread(
            name="consumer-failure",
            target=lambda: results.put(failing.wait_for_change(generation, BOUND)),
        )
        reader.start()
        assert observed.waiting.get(timeout=BOUND) == "consumer-failure"
        failure_clock.configure(failed=True)
        failure_feed.samples.put(EvidenceGap.MISSING)
        assert results.get(timeout=BOUND).snapshot.execution_failure is ExecutionFailure.CLOCK
        reader.join(BOUND)
        assert not reader.is_alive()
    set_stage("verified", spurious=True, consumers=2, stop_notified=True, failure_notified=True)


def wb09_diagnostics() -> None:
    feed, clock = Feed(), AdjustableClock()
    states: list[WatchdogSnapshot] = []
    logger = Recorder(lambda: states.append(monitor.state()))
    monitor = make(feed, clock, logger=logger)
    with running(monitor, feed):
        feed.next(Facts(clock(), integrity_fault=True))
        published = states[-1].capabilities[0]
        assert published.unresolved and published.assessment is not None
        assert published.assessment.result.state is Availability.UNAVAILABLE
        for _ in range(3):
            feed.next(Facts(clock(), integrity_fault=True))
        feed.next(Facts(clock()))
        feed.next(Facts(clock(), recovered=frozenset({Reason.INTEGRITY_VIOLATION})))
        feed.next(Facts(clock(), restriction=Restriction.WAIT_FOR_RETRY))
        feed.next(Facts(clock(), refused=True))
        feed.next(Facts(clock(), broken_criterion=True))
        feed.next(Facts(clock(), broken_criterion=True))
        assert logger.drain() == [
            ("watchdog.consequential_failure", Severity.ERROR, Reliability.IMPORTANT),
            ("watchdog.recovery_evidence", Severity.INFO, Reliability.ROUTINE),
            ("watchdog.capability_degraded", Severity.WARNING, Reliability.ROUTINE),
            ("watchdog.capability_unavailable", Severity.ERROR, Reliability.ROUTINE),
            ("watchdog.assessment_failed", Severity.WARNING, Reliability.ROUTINE),
        ]
        generation = monitor.state().generation
        clock.configure(failed=True)
        feed.samples.put(EvidenceGap.MISSING)
        assert monitor.wait_for_change(generation, BOUND).snapshot.lifecycle is Lifecycle.FAILED
        assert monitor.wait_terminated(BOUND).failed
        assert states[-1].lifecycle is Lifecycle.FAILED
        assert logger.drain() == [
            ("watchdog.execution_failed", Severity.ERROR, Reliability.IMPORTANT)
        ]
    set_stage("verified", status_before_diagnostics=True, fatal_reported=True)


def wb10_diagnostic_isolation() -> None:
    feed, clock = Feed(), AdjustableClock()
    entered, release = Event(), Event()

    def pause_first() -> None:
        if not entered.is_set():
            entered.set()
            release.wait()

    logger = Recorder(pause_first)
    monitor = make(feed, clock, logger=logger)
    with running(monitor, feed):
        try:
            logger.outcomes.put(SubmissionOutcome.REJECTED)
            feed.samples.put(Facts(clock(), refused=True))
            assert entered.wait(BOUND)
            assert assessment(monitor).state is Availability.UNAVAILABLE
        finally:
            release.set()
        feed.enter()
        assert monitor.state().reporting_failures == 1
        for count, response in enumerate(
            (
                SubmissionOutcome.FILTERED,
                SubmissionOutcome.FAILED,
                RuntimeError("synthetic-private-log"),
            ),
            2,
        ):
            feed.next(Facts(clock()))
            logger.outcomes.put(response)
            feed.next(Facts(clock(), refused=True))
            assert assessment(monitor).state is Availability.UNAVAILABLE
            assert monitor.state().reporting_failures == count
        assert len(logger.drain()) == 4
        assert "synthetic-private" not in repr(monitor.state())
    set_stage("verified", unsuccessful_submissions=4, read_while_report_blocked=True)


def wb11_lifecycle() -> None:
    feed, clock = Feed(), AdjustableClock()
    inactive = make(feed, clock)
    assert not inactive.wait_terminated(0).terminated
    inactive.request_stop()
    inactive.request_stop()
    assert inactive.state().lifecycle is Lifecycle.STOPPED
    assert inactive.wait_terminated(0).terminated and not inactive.start()
    failed = make(feed, clock)
    with patch.object(Thread, "start", side_effect=RuntimeError("synthetic-private-start")):
        assert not failed.start()
    assert failed.state().execution_failure is ExecutionFailure.START
    assert failed.wait_terminated(0).terminated and not failed.start()
    monitor = make(feed, clock, interval=60)
    condition = ObservedCondition()
    monitor._condition = condition
    with running(monitor, feed):
        # Observe entry into the actual interruptible worker wait by wrapping wait in this scenario.
        waiting = Event()
        original_wait = condition.wait

        def note(timeout: float | None = None) -> bool:
            waiting.set()
            return original_wait(timeout)

        condition.wait = note
        feed.samples.put(Facts(clock()))
        assert waiting.wait(BOUND)
        monitor.request_stop()
        generation = monitor.state().generation
        monitor.request_stop()
        result = monitor.wait_terminated(BOUND)
        assert result.terminated and not result.failed
        assert monitor.state().generation in (generation, generation + 1)
        assert not monitor.start() and feed.entered.empty()
    # Process control is visible as an abnormal worker exit, not capability uncertainty.
    second_feed = Feed()
    second = make(second_feed, clock)
    with running(second, second_feed):
        second_feed.samples.put(Facts(clock(), process_control=True))
        assert second.wait_terminated(BOUND).failed
        assert second.state().execution_failure is ExecutionFailure.WORKER
        assert entry(second).assessment is None
    set_stage("verified", idle_stop=True, single_use=True, process_control=True)


def wb12_blocked_provider() -> None:
    feed, clock = Feed(), AdjustableClock()
    monitor = make(feed, clock, age=0.1)
    with running(monitor, feed):
        feed.next(Facts(clock()))
        before = monitor.state()
        set_stage("provider-blocked", generation=before.generation)
        clock.configure(offset=1)
        assert before.capabilities[0].assessment is not None
        assert not monitor.state().is_current(PRIMARY, now=clock())
        monitor.request_stop()
        assert monitor.state().lifecycle is Lifecycle.STOPPING
        assert monitor.state().capabilities == before.capabilities
        start = monotonic()
        result = monitor.wait_terminated(0.04)
        elapsed = monotonic() - start
        assert not result.terminated and not result.failed and 0.025 <= elapsed < BOUND
        assert not monitor.start() and feed.entered.empty()
        feed.samples.put(Facts(clock(), refused=True))
        assert monitor.wait_terminated(BOUND).terminated
        assert monitor.state().capabilities == before.capabilities
    set_stage("verified", blocked_timeout=round(elapsed, 4), cooperative_release=True)


def wb13_concurrent_consumers() -> None:
    feed, clock = Feed(), AdjustableClock()
    monitor = make(feed, clock)
    with running(monitor, feed):
        results: Queue[tuple[int, int]] = Queue()
        barrier = Barrier(3, timeout=BOUND)

        def read() -> None:
            snapshot = monitor.state()
            generation = snapshot.generation
            barrier.wait()
            count = 0
            while snapshot.lifecycle is Lifecycle.RUNNING:
                assert [item.capability for item in snapshot.capabilities] == [PRIMARY, LOCAL]
                assert all(len(item.unresolved) <= 2 for item in snapshot.capabilities)
                assert snapshot is not None
                change = monitor.wait_for_change(snapshot.generation, BOUND)
                assert change.changed
                snapshot = change.snapshot
                count += 1
            results.put((generation, count))

        readers = [Thread(target=read) for _ in range(2)]
        for reader in readers:
            reader.start()
        barrier.wait()
        for attempt in range(8):
            feed.next(Facts(clock(), refused=bool(attempt % 2)))
        monitor.request_stop()
        for reader in readers:
            reader.join(BOUND)
            assert not reader.is_alive()
        assert all(results.get_nowait()[1] > 0 for _ in readers)
        assert len(monitor.state().capabilities) == 2
    set_stage("verified", concurrent_readers=2, repeated_publications=8)


def wb14_continuity() -> None:
    feed, clock = Feed(), AdjustableClock()
    monitor = make(feed, clock)

    def route(view: WatchdogSnapshot) -> str:
        slot = view.capabilities[0]
        if (
            view.is_current(PRIMARY, now=clock())
            and not slot.unresolved
            and slot.assessment is not None
            and slot.assessment.result.state is Availability.AVAILABLE
        ):
            return "authoritative"
        return "synthetic-fallback"

    with running(monitor, feed):
        for facts, destination in (
            (Facts(clock()), "authoritative"),
            (Facts(clock(), refused=True), "synthetic-fallback"),
            (EvidenceGap.MISSING, "synthetic-fallback"),
            (Facts(clock() - 10), "synthetic-fallback"),
            (Facts(clock(), integrity_fault=True), "synthetic-fallback"),
            (Facts(clock()), "synthetic-fallback"),
            (Facts(clock(), recovered=frozenset({Reason.INTEGRITY_VIOLATION})), "authoritative"),
        ):
            if isinstance(facts, Facts) and facts.recovered:
                facts = replace(facts, source_at=clock())
            feed.next(facts)
            assert route(monitor.state()) == destination
        clock.configure(offset=2)
        assert route(monitor.state()) == "synthetic-fallback"
    assert route(monitor.state()) == "synthetic-fallback"
    set_stage("verified", branches=["authoritative", "synthetic-fallback"])


CASES = {
    scenario.__name__: scenario
    for scenario in (
        wb01_unresolved,
        wb02_execution_failure,
        wb03_worker_ownership,
        wb04_periodic,
        wb05_immutable_publication,
        wb06_freshness,
        wb07_generation,
        wb08_notification_races,
        wb09_diagnostics,
        wb10_diagnostic_isolation,
        wb11_lifecycle,
        wb12_blocked_provider,
        wb13_concurrent_consumers,
        wb14_continuity,
    )
}


if __name__ == "__main__":
    run_scenario(CASES[sys.argv[1]])
