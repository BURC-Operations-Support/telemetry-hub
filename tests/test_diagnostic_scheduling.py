"""Supervised scheduling acceptance with real admission, SQLite and synthetic persistence."""

import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from queue import Full
from sqlite3 import connect
from threading import Barrier, Event, Lock
from unittest.mock import patch

import pytest
from test_diagnostic_delivery import submit
from test_diagnostic_workers import WAIT, Harness, until
from test_support.logging_scope import run_logging_case
from test_support.scope import run_scenario, set_stage

from telemetryhub.config import (
    ConfigError,
    DiagnosticDeliveryConfig,
    DiagnosticRetryConfig,
    load_config,
)
from telemetryhub.diagnostic_delivery import (
    DeliveryOutcome,
    DeliveryRequest,
    DeliveryStatus,
)
from telemetryhub.diagnostic_journal import JournalError, JournalFailure
from telemetryhub.infrastructure.diagnostic_admission import VolatileAdmission
from telemetryhub.infrastructure.diagnostic_delivery import Metric
from telemetryhub.infrastructure.diagnostic_workers import DeliveryWorkers
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger
from telemetryhub.infrastructure.sqlite_diagnostic_journal import SQLiteDiagnosticJournal
from telemetryhub.operational_logging import (
    PersistenceStatus,
    Reliability,
    Severity,
    SubmissionOutcome,
)

IMPORTANT = Reliability.IMPORTANT
ROUTINE = Reliability.ROUTINE


class Scheduled(Harness):
    def __init__(
        self,
        *,
        batch=1,
        staging=4,
        capacity=16,
        buffer=12,
        weight=4,
        pace=0,
        jitter=0,
        bytes_limit=100_000,
    ):
        super().__init__(batch=batch, staging=staging, capacity=capacity)
        self.config = replace(self.config, max_payload_bytes=bytes_limit, max_batch_records=8)
        self.admission = VolatileAdmission(capacity=buffer, important_reserve=1)
        self.logger = OperationalDiagnosticLogger(admission=self.admission)
        self._time = 100.0
        self._clock_lock = Lock()
        self.schedule = DiagnosticDeliveryConfig(
            journal_retry=DiagnosticRetryConfig(10, 40, jitter),
            destination_retry=DiagnosticRetryConfig(20, 60, jitter),
            dispatch_interval=pace,
            attempt_timeout=12,
            important_weight=weight,
        )
        self.workers = DeliveryWorkers(
            admission=self.admission,
            journal_resource=self.journal_resource,
            destination_resource=self.destination_resource,
            staging_limit=staging,
            delivery_limit=batch,
            clock=self.clock,
            schedule=self.schedule,
            randomness=lambda: 0.5,
        )

    def clock(self) -> float:
        with self._clock_lock:
            return self._time

    def advance(self, to: float) -> None:
        with self._clock_lock:
            assert to >= self._time
            self._time = to
        self.admission.consumer_ready.set()

    def deliveries(self) -> int:
        return sum(label == "destination.persist" for label, _ in self.entries())

    def assert_dispatches(self, target: int) -> None:
        until(lambda: self.deliveries() == target)

    def scheduled_state(self):
        value = self.workers.state().schedule
        assert value is not None
        return value


def _healthy():
    h = Scheduled(pace=5, batch=2)
    entered, release = h.barrier()
    idle = Event()
    real_wait = h.admission.consumer_ready.wait

    def wait(timeout: float | None = None) -> bool:
        if timeout is None:
            idle.set()
        return real_wait(timeout)

    def block(request: DeliveryRequest) -> DeliveryOutcome:
        entered.set()
        assert release.wait(WAIT * 2)
        return h.destination.persist(request)

    h.destination_hook = block
    try:
        with patch.object(h.admission.consumer_ready, "wait", wait):
            assert h.workers.start() and idle.wait(WAIT)
            first = submit(h.logger)
            assert first.confirm(timeout=WAIT).journal_committed and entered.wait(WAIT)
            routine = submit(h.logger, ROUTINE, 2)
            later = submit(h.logger, index=3)
            assert later.confirm(timeout=WAIT).journal_committed
            assert h.deliveries() == 1
            assert routine.confirm(timeout=0).status is PersistenceStatus.PENDING
            release.set()
            until(lambda: h.counts(Metric.RETIRED) == 1)
            h.advance(104)
            assert h.deliveries() == 1
            assert routine.confirm(timeout=0).status is PersistenceStatus.PENDING
            h.advance(105)
            until(lambda: h.counts(Metric.RETIRED) == 2)
            h.advance(110)
            assert routine.confirm(timeout=WAIT).status is PersistenceStatus.PERSISTED
            assert h.counts(Metric.ROUTINE_DISCARDED) == 0
    finally:
        h.close()
    assert [len(r.records) for r in h.destination.attempts] == [1, 1, 1]
    assert [r.deadline for r in h.destination.attempts] == [112, 117, 122]
    assert set(h.destination.committed) == {first.record_id, later.record_id, routine.record_id}
    with SQLiteDiagnosticJournal.reopen(h.config) as journal:
        assert journal.usage().pending == 0


def _fairness():
    for weight in (1, 2, 4):
        h = Scheduled(weight=weight, staging=6)
        originals = [submit(h.logger, index=i) for i in range(6)]
        routines = [submit(h.logger, ROUTINE, i) for i in range(2)]
        original_put = h.workers._requests.put_nowait
        injected = Event()
        publication_ids = []

        def full_once(request: DeliveryRequest) -> None:
            publication_ids.append(request.attempt_id)
            if not injected.is_set():
                injected.set()
                raise Full
            original_put(request)

        try:
            with patch.object(h.workers._requests, "put_nowait", full_once):
                assert h.workers.start() and injected.wait(WAIT)
                until(lambda: h.workers.state().request_blocked)
                assert h.deliveries() == 0
                h.admission.consumer_ready.set()
                for receipt in routines:
                    assert receipt.confirm(timeout=WAIT).status is PersistenceStatus.PERSISTED
                until(lambda: h.counts(Metric.RETIRED) == 6)
        finally:
            h.close()
        assert publication_ids[0] == publication_ids[1]
        expected = [IMPORTANT] * weight + [ROUTINE]
        remaining = 6 - weight
        expected += [IMPORTANT] * min(weight, remaining) + [ROUTINE]
        expected += [IMPORTANT] * (remaining - min(weight, remaining))
        assert [r.records[0].reliability for r in h.destination.attempts] == expected
        assert set(h.destination.committed) == {r.record_id for r in originals + routines}

    h = Scheduled(weight=1, pace=5)
    try:
        original = [submit(h.logger, index=i) for i in range(3)]
        assert h.workers.start()
        until(lambda: h.counts(Metric.RETIRED) == 1)
        h.advance(105)
        until(lambda: h.counts(Metric.RETIRED) == 2)
        late = submit(h.logger, ROUTINE)
        h.advance(110)
        assert late.confirm(timeout=WAIT).status is PersistenceStatus.PERSISTED
        h.advance(115)
        until(lambda: h.counts(Metric.RETIRED) == 3)
    finally:
        h.close()
    assert [r.records[0].record_id for r in h.destination.attempts] == [
        original[0].record_id,
        original[1].record_id,
        late.record_id,
        original[2].record_id,
    ]


def _timing():
    h = Scheduled(jitter=4, batch=2, pace=30)
    initial = [submit(h.logger, index=i) for i in range(2)]
    h.destination.responses = (DeliveryStatus.CONFIRMED, DeliveryStatus.UNCERTAIN)
    failed = Event()

    def retain() -> None:
        if failed.is_set():
            raise JournalError(JournalFailure.UNAVAILABLE)

    h.retain_hook = retain
    try:
        assert h.workers.start()
        until(lambda: h.scheduled_state().destination_retry_at == 122)
        assert h.counts(Metric.RETIRED) == 1 and h.deliveries() == 1
        failed.set()
        deferred = submit(h.logger, index=5)
        until(lambda: h.scheduled_state().journal_retry_at == 112)
        unseen = submit(h.logger, ROUTINE, 7)
        assert unseen.confirm(timeout=WAIT).status is PersistenceStatus.LOST
        assert h.counts(Metric.ROUTINE_DISCARDED) == 1
        h.advance(111)
        assert h.counts(Metric.JOURNAL_FAILURE) == 1 and h.deliveries() == 1
        h.advance(112)
        until(lambda: h.scheduled_state().journal_retry_at == 134)
        assert h.scheduled_state().destination_retry_at == 122
        h.advance(122)
        assert h.deliveries() == 1
        h.destination.responses = ()
        h.advance(130)
        until(lambda: h.counts(Metric.RETIRED) == 2)
        assert h.scheduled_state().journal_retry_at == 134
        failed.clear()
        h.advance(134)
        assert deferred.confirm(timeout=WAIT).journal_committed
        until(lambda: h.scheduled_state().journal_retry_at is None)
        h.advance(160)
        until(lambda: h.counts(Metric.RETIRED) == 3)
        assert h.scheduled_state().destination_retry_at is None
    finally:
        h.close()
    assert set(h.destination.committed) == {r.record_id for r in [*initial, deferred]}

    h = Scheduled()
    try:
        h.destination.responses = (DeliveryStatus.UNCERTAIN,)
        routine = submit(h.logger, ROUTINE)
        assert h.workers.start()
        assert routine.confirm(timeout=WAIT).status is PersistenceStatus.UNCERTAIN
        until(lambda: h.scheduled_state().destination_retry_at == 120)
        assert h.counts(Metric.ROUTINE_DISCARDED) == 0
        later = submit(h.logger)
        assert later.confirm(timeout=WAIT).journal_committed
        assert h.deliveries() == 1
        h.destination.responses = ()
        h.advance(120)
        until(lambda: h.counts(Metric.RETIRED) == 1)
    finally:
        h.close()


def _caps_and_deadline_wait():
    h = Scheduled(jitter=4)
    h.destination.responses = (DeliveryStatus.TRANSIENT_FAILURE,)
    expected = 100
    try:
        first = submit(h.logger)
        assert h.workers.start()
        for attempts, delay in enumerate((22, 42, 60, 60, 60, 60, 60), 1):
            expected += delay
            until(lambda: h.scheduled_state().destination_retry_at == expected)
            assert h.deliveries() == attempts
            assert first.confirm(timeout=0).status is PersistenceStatus.DURABLE
            if attempts == 7:
                h.destination.responses = ()
            h.advance(expected)
        until(lambda: h.counts(Metric.RETIRED) == 1)
        h.destination.responses = (DeliveryStatus.TRANSIENT_FAILURE,)
        after_recovery = submit(h.logger)
        until(lambda: h.scheduled_state().destination_retry_at == expected + 22)
        assert after_recovery.confirm(timeout=0).journal_committed
    finally:
        h.close()

    h = Scheduled()
    h.destination.responses = (DeliveryStatus.TRANSIENT_FAILURE,)
    real_wait = h.admission.consumer_ready.wait
    waits = []

    def elapsed_deadline(timeout: float | None = None) -> bool:
        if timeout is not None and timeout > 0:
            waits.append(timeout)
            with h._clock_lock:
                h._time += timeout
            h.destination.responses = ()
            return False
        return real_wait(timeout)

    try:
        with patch.object(h.admission.consumer_ready, "wait", elapsed_deadline):
            receipt = submit(h.logger)
            assert h.workers.start()
            until(lambda: h.counts(Metric.RETIRED) == 1)
    finally:
        h.close()
    assert waits == [20]
    assert [r.deadline for r in h.destination.attempts] == [112, 132]
    assert set(h.destination.committed) == {receipt.record_id}


def _uncertain_journal():
    h = Scheduled()
    lost_ack = Event()

    def after_commit() -> None:
        if not lost_ack.is_set():
            lost_ack.set()
            raise JournalError(JournalFailure.UNCERTAIN)

    h.retained_hook = after_commit
    try:
        receipt = submit(h.logger)
        assert h.workers.start() and lost_ack.wait(WAIT)
        until(lambda: h.scheduled_state().journal_retry_at == 110)
        assert receipt.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert h.deliveries() == 0
        h.advance(110)
        assert receipt.confirm(timeout=WAIT).journal_committed
        until(lambda: h.counts(Metric.RETIRED) == 1)
        assert set(h.destination.committed) == {receipt.record_id}
    finally:
        h.close()
    trace = h.entries()
    assert sum(label == "journal.open" for label, _ in trace) == 2
    assert sum(label == "journal.retain_batch" for label, _ in trace) == 1
    assert len({tid for label, tid in trace if label.startswith("journal.")}) == 1


def _capacity():
    h = Scheduled(capacity=1, staging=1)
    entered, release = h.barrier()

    def blocked(request: DeliveryRequest) -> DeliveryOutcome:
        entered.set()
        assert release.wait(WAIT * 2)
        return h.destination.persist(request)

    h.destination_hook = blocked
    try:
        first = submit(h.logger)
        assert h.workers.start() and entered.wait(WAIT)
        later = submit(h.logger, index=2)
        until(lambda: h.scheduled_state().capacity_waiting)
        assert h.workers.state().coordinator.staged == (later.record_id,)
        assert later.confirm(timeout=0).status is PersistenceStatus.PENDING
        for now in (111, 150, 175):
            h.advance(now)
        routine = submit(h.logger, ROUTINE)
        assert routine.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert h.scheduled_state().journal_retry_at is None
        assert h.counts(Metric.JOURNAL_FAILURE) == 1
        release.set()
        assert later.confirm(timeout=WAIT).journal_committed
        until(lambda: h.counts(Metric.RETIRED) == 2)
        assert routine.confirm(timeout=WAIT).status is PersistenceStatus.PERSISTED
    finally:
        h.close()
    assert set(h.destination.committed) == {first.record_id, later.record_id, routine.record_id}

    impossible = Scheduled(bytes_limit=10)
    try:
        receipt = submit(impossible.logger)
        assert impossible.workers.start()
        until(
            lambda: (
                impossible.scheduled_state().journal_degraded == "staging_exceeds_empty_capacity"
            )
        )
        impossible.advance(300)
        assert impossible.counts(Metric.JOURNAL_FAILURE) == 1
        assert impossible.workers.state().coordinator.staged == (receipt.record_id,)
        assert not receipt.confirm(timeout=0).journal_committed
    finally:
        impossible.close()


def _retirement():
    h = Scheduled(staging=1)
    fail = Event()
    fail.set()

    def retire() -> None:
        if fail.is_set():
            raise JournalError(JournalFailure.UNAVAILABLE)

    h.retire_hook = retire
    try:
        first = submit(h.logger)
        assert h.workers.start()
        until(lambda: h.scheduled_state().journal_retry_at == 110)
        state = h.workers.state().coordinator
        assert state.retirement_pending == (first.record_id,)
        assert state.counts[Metric.DOWNSTREAM_CONFIRMED] == 1
        second = submit(h.logger, index=2)
        assert second.confirm(timeout=WAIT).journal_committed
        assert h.scheduled_state().journal_retry_at == 110
        h.advance(109)
        assert h.counts(Metric.RETIRED) == 0 and h.deliveries() == 1
        h.advance(110)
        until(lambda: h.scheduled_state().journal_retry_at == 130)
        assert h.counts(Metric.RETIREMENT_FAILURE) == 2
        fail.clear()
        h.advance(130)
        until(lambda: h.counts(Metric.RETIRED) == 2)
    finally:
        h.close()
    assert len(h.destination.attempts) == 2
    assert set(h.destination.committed) == {first.record_id, second.record_id}


def _permanent():
    h = Scheduled()

    def conflict(request: DeliveryRequest) -> DeliveryOutcome:
        record = request.records[0]
        h.destination.committed[record.record_id] = replace(record, message="Different content")
        return h.destination.persist(request)

    h.destination_hook = conflict
    try:
        original = submit(h.logger)
        assert h.workers.start()
        until(lambda: h.scheduled_state().destination_degraded)
        h.advance(500)
        newer = submit(h.logger, index=2)
        assert newer.confirm(timeout=WAIT).journal_committed
        assert h.deliveries() == 1
    finally:
        h.close()
    with SQLiteDiagnosticJournal.reopen(h.config) as journal:
        assert [r.record.record_id for r in journal.pending(limit=2)] == [
            original.record_id,
            newer.record_id,
        ]

    h = Scheduled()
    receipt = submit(h.logger)
    entry = h.admission.take()
    assert entry is not None
    with SQLiteDiagnosticJournal.reopen(h.config) as journal:
        journal.retain(entry.record)
    with connect(h.config.path) as db:
        db.execute("UPDATE pending SET digest = ?", (bytes(32),))
    try:
        assert h.workers.start()
        until(lambda: h.scheduled_state().journal_degraded == JournalFailure.RECORD_INTEGRITY)
        h.advance(500)
        routine = submit(h.logger, ROUTINE)
        assert routine.confirm(timeout=WAIT).status is PersistenceStatus.PERSISTED
        assert h.deliveries() == 1
        assert receipt.confirm(timeout=0).status is PersistenceStatus.PENDING
    finally:
        h.close()


def _burst():
    h = Scheduled(buffer=4, batch=1, staging=1, capacity=2)
    h.destination.responses = (DeliveryStatus.TRANSIENT_FAILURE,)
    try:
        assert h.workers.start()
        first = submit(h.logger)
        until(lambda: h.scheduled_state().destination_retry_at == 120)
        gate = Barrier(9, timeout=WAIT)

        def producer(index: int):
            gate.wait()
            return h.logger.submit(
                Severity.INFO,
                reliability=IMPORTANT,
                event="burst",
                component="test",
                message=f"Synthetic burst {index}",
                request_confirmation=True,
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            future = [pool.submit(producer, i) for i in range(8)]
            gate.wait()
            results = [f.result(WAIT) for f in future]
        assert any(r.outcome is SubmissionOutcome.REJECTED for r in results)
        accepted = [r for r in results if r.outcome is SubmissionOutcome.ACCEPTED]
        assert len(accepted) >= 4
        until(lambda: h.scheduled_state().capacity_waiting)
        assert h.deliveries() == 1
        h.destination.responses = ()
        h.advance(120)
        until(lambda: h.counts(Metric.RETIRED) == len(accepted) + 1)
        assert h.admission.snapshot().pending == 0
        assert all(r.confirm(timeout=0).journal_committed for r in [first, *accepted])
    finally:
        h.close()
    assert set(h.destination.committed) == {r.record_id for r in [first, *accepted]}


CASES = {
    "healthy": _healthy,
    "fairness": _fairness,
    "timing": _timing,
    "caps-and-deadline-wait": _caps_and_deadline_wait,
    "uncertain-journal": _uncertain_journal,
    "capacity": _capacity,
    "retirement": _retirement,
    "permanent": _permanent,
    "burst": _burst,
}


@pytest.mark.parametrize("case", CASES)
def test_lc3_owned_acceptance(tmp_path: Path, case: str) -> None:
    run_logging_case(tmp_path, "test_diagnostic_scheduling", case)


def test_lc3_config_validation(tmp_path: Path) -> None:
    path = tmp_path / "synthetic.yaml"
    prefix = "postgres: {host: test, database: synthetic}\ndiagnostic_delivery:\n"
    settings = (
        "  journal_retry: {initial: 1, maximum: 4, jitter: 0.5}\n"
        "  destination_retry: {initial: 2, maximum: 8, jitter: 1}\n"
        "  dispatch_interval: 0\n  attempt_timeout: 3\n"
    )
    path.write_text(prefix + settings)
    loaded = load_config(path, environ={})
    assert loaded.diagnostic_delivery == DiagnosticDeliveryConfig(
        DiagnosticRetryConfig(1, 4, 0.5), DiagnosticRetryConfig(2, 8, 1), 0, 3
    )
    for invalid in (
        settings + "  important_weight: true\n",
        settings.replace("attempt_timeout: 3", "attempt_timeout: .nan"),
        settings.replace("dispatch_interval: 0", "dispatch_interval: -1"),
        settings.replace("initial: 2", "initial: 20"),
        settings.replace("jitter: 1}", "jitter: -1}"),
    ):
        path.write_text(prefix + invalid)
        with pytest.raises(ConfigError):
            load_config(path, environ={})


if __name__ == "__main__":

    def scenario():
        name = sys.argv[1]
        set_stage(name)
        CASES[name]()

    run_scenario(scenario)
