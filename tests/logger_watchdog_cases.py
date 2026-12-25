"""Actual L-A, SQLite L-B and autonomous L-C in every W-C worker scenario."""

import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from threading import Event
from threading import enumerate as threads
from time import monotonic

from test_diagnostic_combined_failures import PersistentRun
from test_diagnostic_delivery import submit
from test_diagnostic_recovery import _big
from test_diagnostic_workers import WAIT, until
from test_support.persistent_diagnostic_destination import inspect_destination
from test_support.scope import atomic_json, run_scenario, scope_directory, set_stage

from telemetryhub.diagnostic_delivery import DeliveryStatus
from telemetryhub.infrastructure.diagnostic_delivery import Metric
from telemetryhub.infrastructure.diagnostic_format import decode
from telemetryhub.logger_watchdog import (
    LoggerCapability,
    LoggerEvidenceAges,
    LoggerObservation,
    LoggerObservations,
    logger_observation_group,
)
from telemetryhub.operational_logging import (
    PersistenceStatus,
    Reliability,
)
from telemetryhub.watchdog import Availability, Capability, EvidenceGap, Reason
from telemetryhub.watchdog_monitor import (
    AutonomousWatchdog,
    CapabilityStatus,
    ExecutionFailure,
    Lifecycle,
    ObservationGroup,
    WatchdogConfig,
    WatchdogSnapshot,
)

SUBSYSTEM = "qualification-logger"
ROUTINE = LoggerCapability.ROUTINE_ADMISSION
IMPORTANT = LoggerCapability.IMPORTANT_ADMISSION
RETENTION = LoggerCapability.DURABLE_RETENTION
PERSISTENCE = LoggerCapability.DOWNSTREAM_PERSISTENCE
RETIREMENT = LoggerCapability.VERIFIED_RETIREMENT


def capability(scope: LoggerCapability) -> Capability:
    return Capability(SUBSYSTEM, scope.value)


class Fixture(PersistentRun):
    """Published decisions and both durable stores use one disposable test clock domain."""

    def __init__(self, *, journal_limit: int = 4, buffer: int = 4) -> None:
        self._origin = monotonic()
        super().__init__(capacity=journal_limit, staging=1, buffer=buffer)

    def clock(self) -> float:
        return super().clock() + (monotonic() - self._origin)

    def release_retry(self, *, journal: bool) -> None:
        state = self.scheduled_state()
        due = state.journal_retry_at if journal else state.destination_retry_at
        assert due is not None
        self.advance(due + 0.01)

    def checkpoint(self, label: str, monitor: AutonomousWatchdog) -> tuple[set[str], set[str], int]:
        persisted, attempts = inspect_destination(self.destination_path)
        # Independent test-only reader. A second journal owner would correctly
        # refuse the writer lease while the worker is running.
        with closing(sqlite3.connect(self.config.path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            identity, count, size = db.execute(
                "SELECT identity, pending_count, payload_bytes FROM journal_meta"
            ).fetchone()
            rows = db.execute("SELECT record_id, payload, digest FROM pending").fetchall()
        assert identity == str(self.config.expected_identity)
        assert len(rows) == count and sum(len(row[1]) for row in rows) == size
        pending = set()
        for key, payload, digest in rows:
            assert sha256(payload).digest() == digest and str(decode(payload).record_id) == key
            pending.add(key)
        scope = scope_directory()
        assert scope is not None
        progress = self.workers.state().progress
        view = monitor.state()
        atomic_json(
            scope / f"check-{label}.json",
            {
                "pending": sorted(pending),
                "pending_bytes": size,
                "destination": sorted(persisted),
                "attempts": attempts,
                "owner_threads": self.entries(),
                "generation": view.generation,
                "lifecycle": view.lifecycle,
                "reporting_failures": view.reporting_failures,
                "progress": {
                    "retained": progress.retained_at,
                    "confirmed_since": progress.confirmed_since,
                    "retired": progress.retired_at,
                },
                "capabilities": {
                    item.capability.name: {
                        "state": item.assessment.result.state,
                        "reason": item.assessment.result.reason,
                        "gap": item.assessment.result.gap,
                        "source_at": (
                            item.assessment.result.evidence.observed_at
                            if item.assessment.result.evidence
                            else None
                        ),
                        "unresolved": [failure.reason for failure in item.unresolved],
                    }
                    for item in view.capabilities
                    if item.assessment is not None
                },
            },
        )
        return pending, set(persisted), len(attempts)


@dataclass(frozen=True)
class GatedObservations:
    source: LoggerObservations
    unavailable: Event

    def observe(self) -> LoggerObservation | EvidenceGap:
        return EvidenceGap.MISSING if self.unavailable.is_set() else self.source.observe()


@contextmanager
def fixture(*, journal_limit: int = 4, buffer: int = 4) -> Iterator[Fixture]:
    h = Fixture(journal_limit=journal_limit, buffer=buffer)
    try:
        yield h
    finally:
        h.close()


@contextmanager
def monitoring(
    h: Fixture,
    *,
    use_actual_logger: bool = False,
    missing: Event | None = None,
    clock_failure: Event | None = None,
) -> Iterator[AutonomousWatchdog]:
    def clock() -> float:
        if clock_failure and clock_failure.is_set():
            raise ValueError("synthetic-private-clock")
        return h.clock()

    source = LoggerObservations(h.workers, h.clock)
    group = logger_observation_group(
        subsystem=SUBSYSTEM,
        source=source,
        ages=LoggerEvidenceAges(2, 50, 50, 50),
        max_assessment_age=2,
    )
    if missing is not None:
        group = ObservationGroup(GatedObservations(source, missing), group.rules)
    monitor = AutonomousWatchdog(
        config=WatchdogConfig(0.012),
        groups=(group,),
        clock=clock,
        logger=h.logger if use_actual_logger else None,
    )
    assert monitor.start()
    try:
        yield monitor
    finally:
        monitor.request_stop()
        assert monitor.wait_terminated(WAIT).terminated


def status(view: WatchdogSnapshot, scope: LoggerCapability) -> CapabilityStatus:
    return next(item for item in view.capabilities if item.capability == capability(scope))


def expect(
    monitor: AutonomousWatchdog,
    scope: LoggerCapability,
    availability: Availability,
    reason: Reason | None = None,
    *,
    gap: EvidenceGap | None = None,
) -> WatchdogSnapshot:
    limit = monotonic() + WAIT
    view = monitor.state()
    while True:
        item = status(view, scope)
        result = item.assessment
        if (
            result is not None
            and result.result.state is availability
            and (reason is None or result.result.reason is reason)
            and (gap is None or result.result.gap is gap)
        ):
            return view
        remaining = limit - monotonic()
        assert remaining > 0, (scope, availability, reason, view)
        change = monitor.wait_for_change(view.generation, remaining)
        view = change.snapshot


def route(view: WatchdogSnapshot, now: float | None) -> str:
    return (
        "normal"
        if view.supports_normal_use(capability(PERSISTENCE), now=now)
        else "synthetic-fallback"
    )


def healthy() -> None:
    broken_clock = Event()
    with fixture() as h, monitoring(h, clock_failure=broken_clock) as monitor:
        assert h.workers.start()
        expect(monitor, ROUTINE, Availability.AVAILABLE)
        expect(monitor, IMPORTANT, Availability.AVAILABLE)
        until(lambda: h.workers.state().journal.running and h.workers.state().destination.running)
        for scope in (RETENTION, RETIREMENT, PERSISTENCE):
            expect(monitor, scope, Availability.UNKNOWN, gap=EvidenceGap.MISSING)
        assert not h.deliveries()
        entered, release = h.barrier()

        def pause() -> None:
            entered.set()
            assert release.wait(WAIT * 2)

        h.before_destination = pause
        receipt = submit(h.logger)
        assert entered.wait(WAIT)
        retained = expect(monitor, RETENTION, Availability.AVAILABLE)
        assert retained.supports_normal_use(capability(RETENTION), now=h.clock())
        expect(monitor, PERSISTENCE, Availability.UNKNOWN, Reason.OPERATION_PENDING)
        source = LoggerObservations(h.workers, h.clock)
        before = h.entries()
        facts = source.observe()
        assert facts.workers.coordinator.attempt_deadline is not None
        assert h.entries() == before
        assert facts.workers.progress.retained_at is not None
        pending, dest, _ = h.checkpoint("blocked", monitor)
        assert pending == {str(receipt.record_id)} and not dest
        assert len([worker for worker in threads() if worker.name == "telemetry-watchdog"]) == 1
        h.advance(facts.workers.coordinator.attempt_deadline + 0.1)
        expect(monitor, PERSISTENCE, Availability.UNKNOWN, Reason.PROGRESS_NOT_OBSERVED)
        assert receipt.confirm(timeout=0).journal_committed
        release.set()
        expect(monitor, RETIREMENT, Availability.AVAILABLE)
        active = expect(monitor, PERSISTENCE, Availability.AVAILABLE)
        assert active.supports_normal_use(capability(PERSISTENCE), now=h.clock())
        pending, dest, attempts = h.checkpoint("retired", monitor)
        assert not pending and dest == {str(receipt.record_id)} and attempts == 1
        stamp = h.workers.state().progress
        h.advance(h.clock() + 55)
        stale = expect(monitor, PERSISTENCE, Availability.UNKNOWN, gap=EvidenceGap.STALE)
        assert h.workers.state().progress == stamp
        assert route(stale, h.clock()) == "synthetic-fallback"
        generation = stale.generation
        broken_clock.set()
        # The common test clock remains usable for the logger. The watchdog's
        # injected clock fails independently and must wake its consumers.
        assert monitor.wait_for_change(generation, WAIT).changed
        until(lambda: monitor.state().lifecycle is Lifecycle.FAILED)
        failed = monitor.state()
        assert failed.execution_failure is ExecutionFailure.CLOCK
        assert route(failed, None) == "synthetic-fallback"
        assert not failed.supports_normal_use(capability(ROUTINE), now=h.clock())
        owners = {label.split(".")[0]: set() for label, _ in h.entries()}
        for label, thread in h.entries():
            owners[label.split(".")[0]].add(thread)
        assert len(owners["journal"]) == len(owners["destination"]) == 1
        assert owners["journal"].isdisjoint(owners["destination"])
    set_stage(
        "verified", blocked_observations=True, actual_commit_and_retire=True, clock_failed=True
    )


def outage() -> None:
    with fixture() as h, monitoring(h) as monitor:
        assert h.workers.start()
        first = submit(h.logger)
        expect(monitor, RETIREMENT, Availability.AVAILABLE)
        normal = expect(monitor, PERSISTENCE, Availability.AVAILABLE)
        assert route(normal, h.clock()) == "normal"
        h.status = DeliveryStatus.TRANSIENT_FAILURE
        second = submit(h.logger, index=2)
        # The consumer still has a previously positive snapshot at submission.
        assert route(normal, h.clock()) == "normal"
        until(lambda: h.scheduled_state().destination_retry_at is not None)
        unavailable = expect(
            monitor, PERSISTENCE, Availability.UNAVAILABLE, Reason.DEPENDENCY_UNAVAILABLE
        )
        assert unavailable.generation > normal.generation
        assert route(unavailable, h.clock()) == "synthetic-fallback"
        assert second.confirm(timeout=0).status is PersistenceStatus.DURABLE
        assert not second.confirm(timeout=0).journal_retired
        assert expect(monitor, RETENTION, Availability.AVAILABLE).supports_normal_use(
            capability(RETENTION), now=h.clock()
        )
        routine = submit(h.logger, Reliability.ROUTINE, 3)
        assert routine.confirm(timeout=WAIT).status is PersistenceStatus.LOST
        third = submit(h.logger, index=4)
        assert third.confirm(timeout=WAIT).journal_committed
        pending, dest, attempts = h.checkpoint("outage", monitor)
        assert pending == {str(second.record_id), str(third.record_id)}
        assert dest == {str(first.record_id)} and attempts == 2
        h.status = DeliveryStatus.UNCERTAIN
        h.release_retry(journal=False)
        inconclusive = expect(
            monitor, PERSISTENCE, Availability.UNKNOWN, Reason.COMMITMENT_UNCERTAIN
        )
        assert route(inconclusive, h.clock()) == "synthetic-fallback"
        pending, dest, attempts = h.checkpoint("destination-commit-unconfirmed", monitor)
        assert pending == {str(second.record_id), str(third.record_id)}
        assert dest == {str(first.record_id), str(second.record_id)} and attempts == 3
        assert not second.confirm(timeout=0).journal_retired
        until(lambda: (h.scheduled_state().destination_retry_at or 0) > h.clock())
        h.status = DeliveryStatus.CONFIRMED
        h.release_retry(journal=False)
        until(lambda: h.counts(Metric.RETIRED) == 3)
        fresh = expect(monitor, PERSISTENCE, Availability.AVAILABLE)
        assert fresh.generation > unavailable.generation and route(fresh, h.clock()) == "normal"
        pending, dest, _ = h.checkpoint("outage-recovered", monitor)
        assert not pending and dest == {str(r.record_id) for r in (first, second, third)}
        monitor.request_stop()
        assert monitor.wait_terminated(WAIT).terminated
        assert route(monitor.state(), h.clock()) == "synthetic-fallback"
    set_stage("verified", continuity=True, routine_best_effort=True, real_recovery=True)


def pressure() -> None:
    with fixture() as h, monitoring(h) as monitor:
        h.fault = "full"
        receipt, _ = _big(h)
        assert h.workers.start()
        expect(monitor, RETENTION, Availability.UNAVAILABLE, Reason.PHYSICAL_STORAGE_FULL)
        assert not h.scheduled_state().capacity_waiting
        assert receipt.confirm(timeout=0).status is PersistenceStatus.PENDING
        pending, dest, attempted = h.checkpoint("physical-pressure", monitor)
        assert not pending and not dest and attempted == 0
        assert h.workers.state().progress.retained_at is None
        h.clear.set()
        assert not monitor.state().supports_normal_use(capability(RETENTION), now=h.clock())
        until(lambda: h.scheduled_state().journal_retry_at is not None)
        h.release_retry(journal=True)
        expect(monitor, RETENTION, Availability.AVAILABLE)
        expect(monitor, RETIREMENT, Availability.AVAILABLE)
        pending, dest, attempted = h.checkpoint("physical-pressure-recovered", monitor)
        assert not pending and dest == {str(receipt.record_id)} and attempted == 1
        assert h.open_attempts == 1
    set_stage("verified", actual_sqlite_full=True, same_handle_recovery=True)


def uncertain() -> None:
    with fixture() as h, monitoring(h) as monitor:
        h.fault = "ordinary"
        receipt = submit(h.logger)
        assert h.workers.start()
        expect(monitor, RETENTION, Availability.UNAVAILABLE, Reason.DEPENDENCY_UNAVAILABLE)
        until(lambda: h.scheduled_state().journal_retry_at is not None)
        h.fault = "rollback"
        h.release_retry(journal=True)
        expect(monitor, RETENTION, Availability.UNKNOWN, Reason.COMMITMENT_UNCERTAIN)
        assert h.authorizer_denials == ["write", "write", "rollback"]
        until(lambda: h.scheduled_state().journal_reopen_required)
        assert not receipt.confirm(timeout=0).journal_committed
        h.clear.set()
        h.allow_reopen.clear()
        h.release_retry(journal=True)
        until(
            lambda: h.open_attempts == 2 and (h.scheduled_state().journal_retry_at or 0) > h.clock()
        )
        assert h.workers.state().progress.retained_at is None
        pending, dest, attempts = h.checkpoint("uncertain-reopen-failed", monitor)
        assert not pending and not dest and attempts == 0
        entered, release = h.barrier()

        def block_retention() -> None:
            entered.set()
            assert release.wait(WAIT * 2)

        h.retain_hook = block_retention
        h.allow_reopen.set()
        h.release_retry(journal=True)
        assert entered.wait(WAIT)
        assert h.open_attempts == 3
        assert not monitor.state().supports_normal_use(capability(RETENTION), now=h.clock())
        assert h.workers.state().progress.retained_at is None
        pending, dest, _ = h.checkpoint("reopened-before-commit", monitor)
        assert not pending and not dest
        release.set()
        expect(monitor, RETENTION, Availability.AVAILABLE)
        expect(monitor, RETIREMENT, Availability.AVAILABLE)
        pending, dest, attempts = h.checkpoint("reconciled-and-committed", monitor)
        assert not pending and dest == {str(receipt.record_id)} and attempts == 1
        labels = [label for label, _ in h.entries()]
        reopened = max(i for i, label in enumerate(labels) if label == "journal.open")
        assert labels[reopened:].index("journal.reconcile") < labels[reopened:].index(
            "journal.retain_batch"
        )
    set_stage(
        "verified", uncertain_rollback=True, failed_reopen=True, confirmation_after_reconcile=True
    )


def permanent() -> None:
    missing = Event()
    with fixture(journal_limit=2) as h, monitoring(h, missing=missing) as monitor:
        receipt = submit(h.logger)
        with closing(sqlite3.connect(h.destination_path)) as db, db:
            db.execute(
                "INSERT INTO diagnostics (id, content) VALUES (?, ?)",
                (str(receipt.record_id), b"synthetic-conflicting-content"),
            )
        assert h.workers.start()
        failed = expect(monitor, PERSISTENCE, Availability.UNAVAILABLE, Reason.INTEGRITY_VIOLATION)
        assert len(status(failed, PERSISTENCE).unresolved) == 1
        assert receipt.confirm(timeout=0).journal_committed
        second = submit(h.logger, index=2)
        assert second.confirm(timeout=WAIT).journal_committed
        expect(monitor, RETENTION, Availability.AVAILABLE)
        pending, dest, attempts = h.checkpoint("permanent-conflict", monitor)
        assert pending == {str(receipt.record_id), str(second.record_id)}
        assert dest == {str(receipt.record_id)} and attempts == 1
        actual, _ = inspect_destination(h.destination_path)
        assert actual[str(receipt.record_id)] == b"synthetic-conflicting-content"
        staged = submit(h.logger, index=3)
        expect(monitor, RETENTION, Availability.DEGRADED, Reason.CAPACITY_EXHAUSTED)
        assert not staged.confirm(timeout=0).journal_committed
        assert len(status(monitor.state(), PERSISTENCE).unresolved) == 1
        missing.set()
        lost = expect(monitor, PERSISTENCE, Availability.UNKNOWN, gap=EvidenceGap.MISSING)
        assert len(status(lost, PERSISTENCE).unresolved) == 1
        assert route(lost, h.clock()) == "synthetic-fallback"
        h.advance(h.clock() + 80)
        assert h.deliveries() == 1 and h.counts(Metric.RETIRED) == 0
        missing.clear()
        still_failed = expect(
            monitor, PERSISTENCE, Availability.UNAVAILABLE, Reason.INTEGRITY_VIOLATION
        )
        assert len(status(still_failed, PERSISTENCE).unresolved) == 1
    set_stage("verified", actual_identity_conflict=True, preserved_during_observation_gap=True)


def retirement() -> None:
    with fixture() as h, monitoring(h) as monitor:
        h.fault = "retirement-full"
        receipt = submit(h.logger)
        assert h.workers.start()
        expect(monitor, RETIREMENT, Availability.UNAVAILABLE, Reason.PHYSICAL_STORAGE_FULL)
        expect(monitor, PERSISTENCE, Availability.AVAILABLE)
        assert h.workers.state().progress.retired_at is None
        pending, dest, attempts = h.checkpoint("retirement-failed", monitor)
        assert pending == dest == {str(receipt.record_id)} and attempts == 1
        h.clear.set()
        until(lambda: h.scheduled_state().journal_retry_at is not None)
        assert not monitor.state().supports_normal_use(capability(RETIREMENT), now=h.clock())
        h.release_retry(journal=True)
        expect(monitor, RETIREMENT, Availability.AVAILABLE)
        assert h.workers.state().progress.retired_at is not None
        pending, dest, attempts = h.checkpoint("retirement-recovered", monitor)
        assert not pending and dest == {str(receipt.record_id)} and attempts == 1
    set_stage("verified", confirmation_preserved=True, retirement_retried_without_destination=True)


def combined() -> None:
    with fixture(journal_limit=1, buffer=2) as h:
        h.status = DeliveryStatus.TRANSIENT_FAILURE
        first = submit(h.logger)
        assert h.workers.start()
        until(lambda: h.scheduled_state().destination_retry_at is not None)
        staged = submit(h.logger, index=2)
        until(lambda: h.scheduled_state().capacity_waiting)
        queued = [submit(h.logger, index=i) for i in (3, 4)]
        assert h.admission.snapshot().important_free == 0
        initial_refusals = h.admission.snapshot().capacity_rejections
        with monitoring(h, use_actual_logger=True) as monitor:
            expect(monitor, RETENTION, Availability.DEGRADED, Reason.CAPACITY_EXHAUSTED)
            expect(monitor, IMPORTANT, Availability.UNAVAILABLE, Reason.CAPACITY_EXHAUSTED)
            expect(monitor, PERSISTENCE, Availability.UNAVAILABLE, Reason.DEPENDENCY_UNAVAILABLE)
            until(lambda: monitor.state().reporting_failures >= 3)
            assert h.admission.snapshot().capacity_rejections - initial_refusals == (
                monitor.state().reporting_failures
            )
            pending, dest, attempts = h.checkpoint("logical-capacity-and-outage", monitor)
            assert pending == {str(first.record_id)} and not dest and attempts == 1
            assert staged.confirm(timeout=0).status is PersistenceStatus.PENDING
            before_changes = monitor.state().generation
            h.status = DeliveryStatus.CONFIRMED
            h.release_retry(journal=False)
            until(lambda: h.counts(Metric.RETIRED) >= 4)
            expect(monitor, IMPORTANT, Availability.AVAILABLE)
            expect(monitor, RETIREMENT, Availability.AVAILABLE)
            assert monitor.state().generation > before_changes
            pending, dest, _ = h.checkpoint("logical-capacity-reclaimed", monitor)
            assert not pending and {str(r.record_id) for r in (first, staged, *queued)} <= dest
    set_stage(
        "verified", reported_during_real_admission_failure=True, recovered_actual_capacity=True
    )


CASES = {
    case.__name__: case
    for case in (healthy, outage, pressure, uncertain, permanent, retirement, combined)
}


if __name__ == "__main__":
    run_scenario(CASES[sys.argv[1]])
