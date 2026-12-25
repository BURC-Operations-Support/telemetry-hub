"""Owned L-C2 concurrency qualification using real L-A admission and L-B SQLite."""

import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from queue import Full
from threading import Barrier, Event, Lock, Thread, get_ident
from time import monotonic
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from test_diagnostic_delivery import Destination, submit
from test_support.logging_scope import run_logging_case
from test_support.scope import run_scenario, scope_directory, set_stage

from telemetryhub.config import DiagnosticJournalConfig
from telemetryhub.diagnostic_delivery import (
    DeliveryOutcome,
    DeliveryRequest,
    DeliveryStatus,
    RecordOutcome,
)
from telemetryhub.diagnostic_journal import JournalError, JournalFailure
from telemetryhub.infrastructure.diagnostic_admission import VolatileAdmission
from telemetryhub.infrastructure.diagnostic_delivery import DestinationExecutor, Metric
from telemetryhub.infrastructure.diagnostic_workers import DeliveryWorkers
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger
from telemetryhub.infrastructure.sqlite_diagnostic_journal import SQLiteDiagnosticJournal
from telemetryhub.operational_logging import (
    PersistenceStatus,
    Reliability,
    Severity,
    SubmissionOutcome,
)

WAIT = 3.0
CANARY = "synthetic-unsafe-credential-792"


def until(predicate: Callable[[], object]) -> None:
    """Bound observation polling in tests; interleavings use explicit events."""
    deadline = monotonic() + WAIT
    tick = Event()
    while not predicate():
        assert monotonic() < deadline, "Expected state was not published"
        tick.wait(0.005)


class Harness:
    def __init__(self, *, batch: int = 2, staging: int = 1, capacity: int = 12) -> None:
        path = scope_directory()
        assert path is not None
        config = DiagnosticJournalConfig(path / f"{uuid4()}.sqlite", capacity, 100_000, 4)
        with SQLiteDiagnosticJournal.provision(config) as journal:
            self.config = replace(config, expected_identity=journal.identity)
        self.admission = VolatileAdmission(capacity=4, important_reserve=1)
        self.logger = OperationalDiagnosticLogger(admission=self.admission)
        self.destination = Destination()
        self._trace: list[tuple[str, int]] = []
        self._trace_lock = Lock()
        self.retain_hook: Callable[[], None] = lambda: None
        self.retained_hook: Callable[[], None] = lambda: None
        self.retire_hook: Callable[[], None] = lambda: None
        self.destination_hook: Callable[[DeliveryRequest], DeliveryOutcome] = (
            self.destination.persist
        )
        self.dest_cleanup: Callable[[], None] = lambda: None
        self.dest_acquire: Callable[[], None] = lambda: None
        self.releases: list[Event] = []
        self.clock_advanced = Event()
        self.workers = DeliveryWorkers(
            admission=self.admission,
            journal_resource=self.journal_resource,
            destination_resource=self.destination_resource,
            staging_limit=staging,
            delivery_limit=batch,
            clock=lambda: monotonic() + (WAIT * 2 if self.clock_advanced.is_set() else 0),
        )

    def trace(self, label: str) -> None:
        with self._trace_lock:
            self._trace.append((label, get_ident()))

    def entries(self) -> tuple[tuple[str, int], ...]:
        with self._trace_lock:
            return tuple(self._trace)

    def barrier(self) -> tuple[Event, Event]:
        entered, release = Event(), Event()
        self.releases.append(release)
        return entered, release

    @contextmanager
    def journal_resource(self) -> Iterator[Any]:
        self.trace("journal.open")
        with SQLiteDiagnosticJournal.reopen(self.config) as journal:
            try:
                yield JournalProbe(self, journal)
            finally:
                self.trace("journal.close")

    @contextmanager
    def destination_resource(self) -> Iterator[Harness]:
        self.trace("destination.open")
        self.dest_acquire()
        try:
            yield self
        finally:
            self.trace("destination.close")
            self.dest_cleanup()

    def persist(self, request: DeliveryRequest) -> DeliveryOutcome:
        self.trace("destination.persist")
        return self.destination_hook(request)

    def offer(self, kind: Reliability = Reliability.IMPORTANT) -> bool:
        return self.workers.offer_delivery(kind, deadline=monotonic() + WAIT)

    def counts(self, metric: Metric) -> int:
        return self.workers.state().coordinator.counts[metric]

    def close(self) -> None:
        for release in self.releases:
            release.set()
        self.workers.request_stop()
        assert self.workers.wait_terminated(WAIT).terminated


class JournalProbe:
    def __init__(self, harness: Harness, journal: SQLiteDiagnosticJournal) -> None:
        self.harness, self.journal = harness, journal

    def __getattr__(self, key: str) -> Any:
        def invoke(*args: Any, **kwargs: Any) -> Any:
            self.harness.trace("journal." + key)
            if key == "retain_batch":
                self.harness.retain_hook()
            if key == "retire":
                self.harness.retire_hook()
            result = getattr(self.journal, key)(*args, **kwargs)
            if key == "retain_batch":
                self.harness.retained_hook()
            return result

        return invoke


def _healthy() -> None:
    h = Harness()
    assert not h.entries()
    assert not h.workers.state().started
    assert not h.workers.wait_terminated(0).terminated
    receipt = submit(h.logger)
    gate = Barrier(3, timeout=WAIT)

    def start() -> bool:
        gate.wait()
        return h.workers.start()

    try:
        with ThreadPoolExecutor(max_workers=2) as callers:
            starts = [callers.submit(start) for _ in range(2)]
            gate.wait()
            assert sorted(f.result(WAIT) for f in starts) == [False, True]
        assert not h.workers.start()
        assert receipt.confirm(timeout=WAIT).status is PersistenceStatus.DURABLE
        until(lambda: not h.workers.state().unresolved_volatile)
        before = h.workers.state()
        assert before.coordinator.attempt_id is None and not before.unresolved_volatile
        assert h.offer()
        until(lambda: h.counts(Metric.RETIRED) == 1)
        assert h.workers.state().coordinator.attempt_size == 0
    finally:
        h.close()
    trace = h.entries()
    journal_threads = {tid for label, tid in trace if label.startswith("journal.")}
    destination_threads = {tid for label, tid in trace if label.startswith("destination.")}
    assert len(journal_threads) == len(destination_threads) == 1
    assert journal_threads.isdisjoint(destination_threads | {get_ident()})
    assert get_ident() not in destination_threads
    assert [label for label, _ in trace].count("journal.open") == 1
    assert [label for label, _ in trace].count("destination.open") == 1
    assert ("journal.close", next(iter(journal_threads))) in trace
    assert ("destination.close", next(iter(destination_threads))) in trace
    assert not h.workers.start()
    record = h.destination.committed[receipt.record_id]
    assert record.event == "synthetic.observation" and record.message == "Safe observation 1"
    assert record.context["index"][0] == 1  # type: ignore[index]
    with SQLiteDiagnosticJournal.reopen(h.config) as journal:
        assert journal.usage().pending == 0


def _blocked() -> None:
    h = Harness(staging=1)
    entered, release = h.barrier()
    retaining, allow_retain = h.barrier()

    def block(request: DeliveryRequest) -> DeliveryOutcome:
        entered.set()
        assert release.wait(WAIT * 2)
        return h.destination.persist(request)

    def hold_journal() -> None:
        retaining.set()
        assert allow_retain.wait(WAIT * 2)

    h.destination_hook = block
    try:
        assert h.workers.start()
        first = submit(h.logger)
        assert first.confirm(timeout=WAIT).status is PersistenceStatus.DURABLE
        assert h.offer() and entered.wait(WAIT)
        original = h.workers.state().coordinator.attempt_id
        assert original is not None
        h.clock_advanced.set()
        h.retain_hook = hold_journal
        staged = submit(h.logger)
        assert retaining.wait(WAIT)
        queued = [submit(h.logger, index=i) for i in range(4)]
        refused = h.logger.submit(
            Severity.INFO,
            reliability=Reliability.IMPORTANT,
            event="verify.full",
            component="test",
            message="Synthetic capacity probe",
        )
        assert refused.outcome is SubmissionOutcome.REJECTED
        assert h.admission.snapshot().pending == 4
        assert not staged.confirm(timeout=0).journal_committed
        assert h.workers.state().coordinator.staged == (staged.record_id,)
        allow_retain.set()
        for receipt in [staged, *queued]:
            assert receipt.confirm(timeout=WAIT).status is PersistenceStatus.DURABLE
        assert not release.is_set()
        assert h.workers.state().coordinator.attempt_id == original
        assert not h.offer()
        assert sum(label == "destination.persist" for label, _ in h.entries()) == 1
        release.set()
        until(lambda: h.counts(Metric.RETIRED) == 1)
    finally:
        h.close()
    with SQLiteDiagnosticJournal.reopen(h.config) as journal:
        page = journal.pending(limit=4)
        tail = journal.pending(limit=4, after=page[-1].sequence)
        assert [entry.record.record_id for entry in (*page, *tail)] == [
            receipt.record_id for receipt in [staged, *queued]
        ]
        assert journal.usage().pending == 5


def _mailbox() -> None:
    h = Harness()
    blocked_request, blocked_outcome = Event(), Event()
    request_ids = []
    workers = h.workers
    send = workers._requests.put_nowait
    publish = workers._outcomes.put_nowait

    def request_full(request: DeliveryRequest) -> None:
        request_ids.append(request.attempt_id)
        if not blocked_request.is_set():
            blocked_request.set()
            raise Full
        send(request)

    def outcome_full(outcome: DeliveryOutcome) -> None:
        if not blocked_outcome.is_set():
            publish(DeliveryOutcome(uuid4()))
            blocked_outcome.set()
            raise Full
        publish(outcome)

    try:
        assert workers._requests.maxsize == workers._outcomes.maxsize == 1
        with (
            patch.object(workers._requests, "put_nowait", request_full),
            patch.object(workers._outcomes, "put_nowait", outcome_full),
        ):
            assert workers.start()
            receipt = submit(h.logger)
            assert receipt.confirm(timeout=WAIT).status is PersistenceStatus.DURABLE
            assert h.offer() and blocked_request.wait(WAIT)
            until(lambda: workers.state().request_blocked)
            assert not h.offer()
            assert not h.destination.attempts
            assert workers.retry_journal()
            assert blocked_outcome.wait(WAIT)
            until(lambda: h.counts(Metric.RETIRED) == 1)
        assert len(request_ids) == 2 and len(set(request_ids)) == 1
        assert h.counts(Metric.INVALID_OUTCOME) == 1
        assert workers.state().mailbox_failures == (1, 1)
        assert workers.state().outcome_pending == 0
        assert list(h.destination.committed) == [receipt.record_id]
    finally:
        h.close()


def _outcomes() -> None:
    h = Harness(batch=3)
    try:
        receipts = [submit(h.logger, index=i) for i in range(3)]
        assert h.workers.start()
        for receipt in receipts:
            assert receipt.confirm(timeout=WAIT).journal_committed
        h.destination_hook = lambda request: DeliveryOutcome(
            request.attempt_id,
            (RecordOutcome(uuid4(), DeliveryStatus.CONFIRMED, request.records[0]),),
        )
        assert h.offer()
        until(lambda: h.counts(Metric.INVALID_OUTCOME) == 1)
        assert not h.destination.committed and h.counts(Metric.RETIRED) == 0
        h.destination_hook = lambda request: DeliveryOutcome(
            request.attempt_id,
            (
                RecordOutcome(
                    request.records[0].record_id, DeliveryStatus.CONFIRMED, request.records[1]
                ),
            ),
        )
        until(lambda: h.workers.state().coordinator.attempt_id is None)
        assert h.offer()
        until(lambda: h.counts(Metric.INVALID_OUTCOME) == 2)
        retired_reports = []

        def partial(request: DeliveryRequest) -> DeliveryOutcome:
            report = h.destination.persist(request)
            retired_reports.append(report)
            return report

        h.destination.responses = (DeliveryStatus.CONFIRMED, None, DeliveryStatus.TRANSIENT_FAILURE)
        h.destination_hook = partial
        until(lambda: h.workers.state().coordinator.attempt_id is None)
        assert h.offer()
        until(lambda: h.counts(Metric.RETIRED) == 1)
        h.workers._outcomes.put_nowait(retired_reports[0])
        assert h.workers.retry_journal()
        until(lambda: h.counts(Metric.INVALID_OUTCOME) == 3)
        assert h.counts(Metric.RETIRED) == h.counts(Metric.DOWNSTREAM_CONFIRMED) == 1
        assert all(receipt.confirm(timeout=0).journal_committed for receipt in receipts)
    finally:
        h.close()
    with SQLiteDiagnosticJournal.reopen(h.config) as journal:
        assert [r.record.record_id for r in journal.pending(limit=3)] == [
            receipt.record_id for receipt in receipts[1:]
        ]


def _journal_failures() -> None:
    h = Harness(capacity=2)
    entered, release = h.barrier()
    write_failed, fail_write = h.barrier()
    repair_write = Event()
    repair_retirement = Event()

    def block(request: DeliveryRequest) -> DeliveryOutcome:
        entered.set()
        assert release.wait(WAIT * 2)
        return h.destination.persist(request)

    def write() -> None:
        if not repair_write.is_set():
            write_failed.set()
            assert fail_write.wait(WAIT * 2)
            raise JournalError(JournalFailure.UNAVAILABLE)

    def retire() -> None:
        if not repair_retirement.is_set():
            raise JournalError(JournalFailure.UNAVAILABLE)

    h.destination_hook = block
    h.retire_hook = retire
    try:
        assert h.workers.start()
        first = submit(h.logger)
        assert first.confirm(timeout=WAIT).journal_committed
        assert h.offer() and entered.wait(WAIT)
        h.retain_hook = write
        staged = submit(h.logger)
        assert write_failed.wait(WAIT)
        next_receipt = submit(h.logger, index=3)
        assert h.workers.state().coordinator.staged == (staged.record_id,)
        assert h.admission.snapshot().pending == 1
        assert staged.confirm(timeout=0).status is PersistenceStatus.PENDING
        release.set()
        until(lambda: h.workers.state().outcome_pending == 1)
        assert not fail_write.is_set() and not h.counts(Metric.DOWNSTREAM_CONFIRMED)
        fail_write.set()
        until(lambda: h.counts(Metric.JOURNAL_FAILURE) == 1)
        until(lambda: h.counts(Metric.RETIREMENT_FAILURE) == 1)
        assert h.counts(Metric.DOWNSTREAM_CONFIRMED) == 1
        assert h.counts(Metric.RETIRED) == 0
        assert h.workers.state().coordinator.retirement_pending == (first.record_id,)
        assert not h.offer()
        repair_write.set()
        assert h.workers.retry_journal()
        assert staged.confirm(timeout=WAIT).journal_committed
        until(lambda: h.counts(Metric.JOURNAL_FAILURE) >= 2)  # pending queue meets full journal
        assert not next_receipt.confirm(timeout=0).journal_committed
        repair_retirement.set()
        assert h.workers.retry_journal()
        assert next_receipt.confirm(timeout=WAIT).journal_committed
        assert h.counts(Metric.RETIRED) == 1 and len(h.destination.attempts) == 1
    finally:
        h.close()
    with SQLiteDiagnosticJournal.reopen(h.config) as journal:
        assert [item.record.record_id for item in journal.pending(limit=2)] == [
            staged.record_id,
            next_receipt.record_id,
        ]


def _notifications() -> None:
    h = Harness()
    boundary, proceed = h.barrier()
    idle, wake_wait = h.barrier()
    real_wait = h.admission.consumer_ready.wait
    waits = 0

    def intercepted_wait(timeout: float | None = None) -> bool:
        nonlocal waits
        waits += 1
        if waits == 2:
            boundary.set()
            assert proceed.wait(WAIT)
        if waits == 3:
            idle.set()
            assert wake_wait.wait(WAIT)
        return real_wait(timeout)

    try:
        with patch.object(h.admission.consumer_ready, "wait", intercepted_wait):
            assert h.workers.start() and boundary.wait(WAIT)
            receipt = submit(h.logger)
            for _ in range(8):
                h.admission.consumer_ready.set()
            proceed.set()
            assert receipt.confirm(timeout=WAIT).journal_committed
            assert idle.wait(WAIT)
            assert waits == 3
            h.workers.request_stop()
            wake_wait.set()
            assert h.workers.wait_terminated(WAIT).terminated
    finally:
        h.close()
    assert sum(label == "journal.retain_batch" for label, _ in h.entries()) == 1


def _stop_blocked() -> None:
    h = Harness()
    entered, release = h.barrier()
    journal_busy, release_journal = h.barrier()

    def block(request: DeliveryRequest) -> DeliveryOutcome:
        entered.set()
        assert release.wait(WAIT * 2)
        return h.destination.persist(request)

    def block_journal() -> None:
        journal_busy.set()
        assert release_journal.wait(WAIT * 2)

    h.destination_hook = block
    try:
        assert h.workers.start()
        receipt = submit(h.logger)
        assert receipt.confirm(timeout=WAIT).journal_committed
        assert h.offer() and entered.wait(WAIT)
        h.retain_hook = block_journal
        staged = submit(h.logger, index=2)
        assert journal_busy.wait(WAIT)
        h.workers.request_stop()
        h.workers.request_stop()
        real_join = Thread.join
        budgets = []

        def observe_join(thread: Thread, timeout: float | None = None) -> None:
            budgets.append(timeout)
            real_join(thread, timeout)

        since = monotonic()
        with patch.object(Thread, "join", observe_join):
            result = h.workers.wait_terminated(0.05)
        elapsed = monotonic() - since
        assert not result.terminated and elapsed < 0.7
        assert len(budgets) == 2
        assert budgets[0] is not None and 0 < budgets[0] <= 0.05
        assert budgets[1] is not None and 0 <= budgets[1] < 0.015
        assert h.workers.state().stop_requested and not h.offer()
        assert h.workers.state().coordinator.attempt_id is not None
        assert "destination.close" not in {label for label, _ in h.entries()}
        assert receipt.confirm(timeout=0).status is PersistenceStatus.DURABLE
        assert not h.workers.start()
        release_journal.set()
        assert staged.confirm(timeout=WAIT).journal_committed
        until(lambda: h.workers.state().journal.finished)
        assert not h.workers.wait_terminated(0).terminated
        release.set()
    finally:
        h.close()
    final = h.workers.state()
    assert final.coordinator.attempt_id is not None and final.outcome_pending == 1
    with SQLiteDiagnosticJournal.reopen(h.config) as journal:
        assert journal.inspect(h.destination.attempts[0].records[0].record_id) is not None


def _failures_and_observation() -> None:
    h = Harness()
    release, proceed = h.barrier()

    def init_failure() -> None:
        release.set()
        assert proceed.wait(WAIT)
        raise RuntimeError(CANARY)

    h.dest_acquire = init_failure
    try:
        assert h.workers.start() and release.wait(WAIT)
        receipt = submit(h.logger)
        assert receipt.confirm(timeout=WAIT).journal_committed
        snapshot = h.workers.state()
        with pytest.raises(FrozenInstanceError):
            snapshot.started = False  # type: ignore[misc]
        with pytest.raises(TypeError):
            snapshot.coordinator.counts[Metric.RETIRED] = 1  # type: ignore[index]
        proceed.set()
        until(lambda: h.workers.state().destination.failure == "acquisition")
        assert not h.offer() and not h.workers.start()
        assert submit(h.logger, index=2).confirm(timeout=WAIT).journal_committed
        assert h.counts(Metric.RETIRED) == 0
        assert CANARY not in repr(h.workers.state())
    finally:
        h.close()
    assert h.workers.wait_terminated(0).failed

    h = Harness()
    h.dest_cleanup = lambda: (_ for _ in ()).throw(RuntimeError(CANARY))
    try:
        assert h.workers.start()
        assert submit(h.logger).confirm(timeout=WAIT).journal_committed
        until(lambda: h.workers.state().destination.running)
    finally:
        h.close()
    assert h.workers.state().destination.cleanup_failed
    assert h.workers.wait_terminated(0).failed
    assert CANARY not in repr(h.workers.state())


def _reopening_and_executor_failure() -> None:
    h = Harness()
    lose_ack = Event()

    def after_commit() -> None:
        if not lose_ack.is_set():
            lose_ack.set()
            raise JournalError(JournalFailure.UNCERTAIN)

    def fail_execution(executor: DestinationExecutor, request: DeliveryRequest) -> DeliveryOutcome:
        raise RuntimeError(CANARY)

    h.retained_hook = after_commit
    try:
        assert h.workers.start()
        receipt = submit(h.logger)
        assert lose_ack.wait(WAIT)
        until(lambda: h.counts(Metric.JOURNAL_FAILURE) == 1)
        assert not receipt.confirm(timeout=0).journal_committed
        assert h.workers.state().coordinator.staged == (receipt.record_id,)
        assert h.workers.retry_journal(reopen=True)
        assert receipt.confirm(timeout=WAIT).journal_committed
        with patch.object(DestinationExecutor, "execute", fail_execution):
            assert h.offer()
            until(lambda: h.workers.state().destination.failure == "execution")
        held = h.workers.state().coordinator.attempt_id
        assert held is not None
        following = submit(h.logger, index=123)
        assert following.confirm(timeout=WAIT).journal_committed
        assert h.workers.state().coordinator.attempt_id == held
        assert not h.offer() and not h.workers.start()
        assert CANARY not in repr(h.workers.state())
    finally:
        h.close()
    with SQLiteDiagnosticJournal.reopen(h.config) as journal:
        assert [entry.record.record_id for entry in journal.pending(limit=2)] == [
            receipt.record_id,
            following.record_id,
        ]
    trace = h.entries()
    assert [label for label, _ in trace].count("journal.open") == 2
    assert len({tid for label, tid in trace if label.startswith("journal.")}) == 1
    assert not h.destination.committed
    assert h.workers.wait_terminated(0).failed


def _repeated() -> None:
    for cycle in range(3):
        h = Harness()
        try:
            assert h.workers.start()
            gate = Barrier(3, timeout=WAIT)

            def producer(kind: Reliability, index: int):
                gate.wait()
                return submit(h.logger, kind, index)

            with ThreadPoolExecutor(max_workers=2) as callers:
                a = callers.submit(producer, Reliability.IMPORTANT, cycle)
                b = callers.submit(producer, Reliability.ROUTINE, cycle)
                gate.wait()
                important, routine = a.result(WAIT), b.result(WAIT)
            assert important.confirm(timeout=WAIT).journal_committed
            assert h.offer(Reliability.ROUTINE)
            result = routine.confirm(timeout=WAIT)
            assert result.status is PersistenceStatus.PERSISTED and not result.journal_committed
            until(lambda: h.workers.state().coordinator.attempt_id is None)
            assert h.offer()
            until(lambda: h.counts(Metric.RETIRED) == 1)
            assert set(h.destination.committed) == {important.record_id, routine.record_id}
        finally:
            h.close()
        assert not h.workers.state().unresolved_volatile
        assert [label for label, _ in h.entries()].count("destination.open") == 1


SCENARIOS = {
    "healthy": _healthy,
    "blocked": _blocked,
    "mailbox": _mailbox,
    "outcomes": _outcomes,
    "journal-failures": _journal_failures,
    "notifications": _notifications,
    "stop-blocked": _stop_blocked,
    "failures-and-observation": _failures_and_observation,
    "reopening-and-executor-failure": _reopening_and_executor_failure,
    "repeated": _repeated,
}


@pytest.mark.parametrize("name", SCENARIOS)
def test_lc2_owned_acceptance(tmp_path: Path, name: str) -> None:
    run_logging_case(tmp_path, "test_diagnostic_workers", name)


if __name__ == "__main__":

    def scenario() -> None:
        name = sys.argv[1]
        set_stage(name)
        SCENARIOS[name]()

    run_scenario(scenario)
