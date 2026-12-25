"""L-C4.2 assembled logging and delivery failure qualification."""

import json
import sqlite3
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from test_diagnostic_delivery import submit
from test_diagnostic_recovery import Faulted
from test_diagnostic_workers import WAIT, until
from test_support.logging_scope import run_logging_case
from test_support.persistent_diagnostic_destination import (
    PersistentDestination,
    inspect_destination,
    provision_destination,
    wire,
)
from test_support.scope import atomic_json, run_scenario, scope_directory, set_stage

from telemetryhub.diagnostic_delivery import DeliveryRequest, DeliveryStatus
from telemetryhub.diagnostic_journal import JournalFailure
from telemetryhub.infrastructure.diagnostic_admission import AdmissionOutcome, VolatileAdmission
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
CANARY = "synthetic-private-retirement-error-43"


class PersistentRun(Faulted):
    def __init__(self, **limits: Any) -> None:
        super().__init__(**limits)
        scope = scope_directory()
        assert scope is not None
        self.destination_path = scope / f"{uuid4()}.sqlite"
        provision_destination(self.destination_path)
        self.status = DeliveryStatus.CONFIRMED
        self.before_destination = lambda: None
        self.buffer_capacity = limits.get("buffer", 12)
        self.staging_bound = limits.get("staging", 4)
        self.delivery_bound = limits.get("batch", 1)
        self.workers = self._workers_for_admission()

    @contextmanager
    def persistent_destination(self) -> Iterator[PersistentDestination]:
        self.trace("destination.open")
        with closing(sqlite3.connect(self.destination_path.as_uri() + "?mode=rw", uri=True)) as db:
            try:
                yield PersistentDestination(
                    db,
                    policy=lambda req: (self.status,) * len(req.records),
                    before=self._begin_destination,
                    after=lambda: None,
                )
            finally:
                self.trace("destination.close")
                self.dest_cleanup()

    def _begin_destination(self) -> None:
        self.trace("destination.persist")
        self.before_destination()

    def new_instance(self) -> None:
        """Explicit test composition after verifying the earlier owners exited."""
        assert self.workers.wait_terminated(0).terminated
        self.admission = VolatileAdmission(capacity=self.buffer_capacity, important_reserve=1)
        self.logger = OperationalDiagnosticLogger(admission=self.admission)
        self.workers = self._workers_for_admission()

    def _workers_for_admission(self) -> DeliveryWorkers:
        return DeliveryWorkers(
            admission=self.admission,
            journal_resource=self.journal_resource,
            destination_resource=self.persistent_destination,
            staging_limit=self.staging_bound,
            delivery_limit=self.delivery_bound,
            clock=self.clock,
            schedule=self.schedule,
        )

    def inspect(self, label: str):
        durable, attempts = inspect_destination(self.destination_path)
        with SQLiteDiagnosticJournal.reopen(self.config) as journal:
            usage = journal.usage()
        scope = scope_directory()
        assert scope is not None
        atomic_json(
            scope / f"inspection-{label}.json",
            {
                "committed": {key: json.loads(payload) for key, payload in durable.items()},
                "attempts": attempts,
                "pending_count": usage.pending,
                "pending_bytes": usage.payload_bytes,
                "worker_threads": self.entries(),
            },
        )
        return durable, attempts, usage


def _outage() -> None:
    h = PersistentRun(capacity=2, staging=1, buffer=4)
    h.status = DeliveryStatus.UNCERTAIN
    returned_idle = Event()
    real_wait = h.admission.consumer_ready.wait

    def observe_wait(timeout: float | None = None) -> bool:
        if timeout is None and h.counts(Metric.RETIRED) == 7:
            returned_idle.set()
        return real_wait(timeout)

    try:
        with patch.object(h.admission.consumer_ready, "wait", observe_wait):
            assert h.workers.start()
            first = submit(h.logger)
            until(lambda: h.scheduled_state().destination_retry_at == 120)
            abandoned = submit(h.logger, ROUTINE)
            assert abandoned.confirm(timeout=WAIT).status is PersistenceStatus.LOST
            second = submit(h.logger, index=2)
            assert second.confirm(timeout=WAIT).journal_committed
            staged = submit(h.logger, index=3)
            until(lambda: h.scheduled_state().capacity_waiting)
            queued = [submit(h.logger, index=i) for i in range(4, 8)]
            refused = h.logger.submit(
                Severity.INFO,
                reliability=IMPORTANT,
                event="synthetic.refused",
                component="lc4",
                message="Saturated synthetic admission",
            )
            assert refused.outcome is SubmissionOutcome.REJECTED
            assert h.admission.snapshot().pending == 4
            assert h.workers.state().coordinator.staged == (staged.record_id,)
            assert not staged.confirm(timeout=0).journal_committed
            h.status = DeliveryStatus.TRANSIENT_FAILURE
            h.advance(120)
            until(lambda: h.scheduled_state().destination_retry_at == 160)
            assert h.counts(Metric.JOURNAL_FAILURE) == 1
            assert h.counts(Metric.RETIRED) == 0
            h.status = DeliveryStatus.CONFIRMED
            h.advance(160)
            assert returned_idle.wait(WAIT)
            assert all(
                r.confirm(timeout=0).journal_committed for r in [first, second, staged, *queued]
            )
    finally:
        h.close()
    dest, attempts, usage = h.inspect("outage-recovered")
    assert usage.pending == usage.payload_bytes == 0
    assert set(dest) == {str(r.record_id) for r in [first, second, staged, *queued]}
    assert [row[2] for row in attempts[:3]] == [
        "uncertain_new",
        "transient_failure",
        "confirmed_existing",
    ]


def _combined_orders() -> None:
    for order in ("journal-first", "destination-first"):
        h = PersistentRun()
        h.status = DeliveryStatus.TRANSIENT_FAILURE
        try:
            assert h.workers.start()
            first = submit(h.logger)
            until(lambda: h.scheduled_state().destination_retry_at == 120)
            h.fault = "ordinary"
            second = submit(h.logger, index=2)
            until(lambda: h.scheduled_state().journal_retry_at == 110)
            state = h.workers.state().coordinator
            assert state.staged == (second.record_id,) and state.attempt_id is None
            assert not second.confirm(timeout=0).journal_committed
            assert first.confirm(timeout=0).journal_committed
            if order == "journal-first":
                h.clear.set()
                h.advance(110)
                assert second.confirm(timeout=WAIT).journal_committed
                assert h.scheduled_state().destination_retry_at == 120
                assert h.deliveries() == 1
                h.status = DeliveryStatus.CONFIRMED
                h.advance(120)
            else:
                h.advance(110)
                until(lambda: h.scheduled_state().journal_retry_at == 130)
                h.status = DeliveryStatus.CONFIRMED
                h.advance(120)
                until(lambda: h.counts(Metric.RETIRED) == 1)
                assert h.scheduled_state().journal_retry_at == 130
                assert second.confirm(timeout=0).status is PersistenceStatus.PENDING
                h.clear.set()
                h.advance(130)
            until(lambda: h.counts(Metric.RETIRED) == 2)
        finally:
            h.close()
        dest, attempts, usage = h.inspect(order)
        assert set(dest) == {str(first.record_id), str(second.record_id)}
        assert usage.pending == 0 and h.open_attempts == 1
        assert [row[2] for row in attempts] == [
            "transient_failure",
            "confirmed_new",
            "confirmed_new",
        ]


def _pressure() -> None:
    h = PersistentRun(staging=1, capacity=2)
    h.fault = "retirement-full"
    try:
        first = submit(h.logger)
        assert h.workers.start()
        until(lambda: h.scheduled_state().journal_retry_at == 110)
        view = h.workers.state().coordinator
        assert view.retirement_pending == (first.record_id,)
        assert view.counts[Metric.DOWNSTREAM_CONFIRMED] == 1
        assert view.counts[Metric.RETIRED] == 0
        large = h.logger.submit(
            Severity.INFO,
            reliability=IMPORTANT,
            event="synthetic.pressure",
            component="lc4",
            message="y" * 40_000,
            context={"safe": True},
            request_confirmation=True,
        )
        assert large.outcome is SubmissionOutcome.ACCEPTED
        until(lambda: h.counts(Metric.JOURNAL_FAILURE) == 1)
        view = h.workers.state().coordinator
        assert (
            view.staging_failure is not None
            and view.staging_failure.category == JournalFailure.STORAGE_FULL
        )
        assert view.staged == (large.record_id,) and h.deliveries() == 1
        assert not large.confirm(timeout=0).journal_committed
        assert h.scheduled_state().journal_retry_at == 110
        persisted, _ = inspect_destination(h.destination_path)
        assert set(persisted) == {str(first.record_id)}
        h.clear.set()
        h.advance(110)
        assert large.confirm(timeout=WAIT).journal_committed
        until(lambda: h.counts(Metric.RETIRED) == 2)
    finally:
        h.close()
    dest, attempts, usage = h.inspect("physical-pressure")
    assert [row[1] for row in attempts] == [str(first.record_id), str(large.record_id)]
    assert usage.pending == usage.payload_bytes == 0
    assert json.loads(dest[str(large.record_id)])["context"] == {"safe": True}


def _burst_recovery() -> None:
    h = PersistentRun(capacity=6, buffer=5, staging=3, weight=1)
    h.status = DeliveryStatus.TRANSIENT_FAILURE
    entered, release = h.barrier()
    returned_idle = Event()
    real_wait = h.admission.consumer_ready.wait

    def observe_wait(timeout: float | None = None) -> bool:
        if timeout is None and h.counts(Metric.RETIRED) == 6:
            returned_idle.set()
        return real_wait(timeout)

    def hold_first_recovery() -> None:
        if h.status is DeliveryStatus.CONFIRMED and not entered.is_set():
            entered.set()
            assert release.wait(WAIT * 2)

    h.before_destination = hold_first_recovery
    try:
        with patch.object(h.admission.consumer_ready, "wait", observe_wait):
            assert h.workers.start()
            first = submit(h.logger)
            until(lambda: h.scheduled_state().destination_retry_at == 120)
            backlog = [submit(h.logger, index=i) for i in (2, 3)]
            assert all(r.confirm(timeout=WAIT).journal_committed for r in backlog)
            h.status = DeliveryStatus.CONFIRMED
            h.advance(120)
            assert entered.wait(WAIT)
            outstanding = h.workers.state().coordinator.attempt_id
            assert outstanding is not None
            barrier = Barrier(5, timeout=WAIT)

            def produce(index: int):
                barrier.wait()
                return submit(h.logger, ROUTINE if index == 0 else IMPORTANT, index=10 + index)

            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(produce, i) for i in range(4)]
                barrier.wait()
                routine, *important = [item.result(WAIT) for item in futures]
            assert all(r.confirm(timeout=WAIT).journal_committed for r in important)
            assert routine.confirm(timeout=0).status is PersistenceStatus.PENDING
            assert h.workers.state().coordinator.attempt_id == outstanding and h.deliveries() == 2
            release.set()
            assert routine.confirm(timeout=WAIT).status is PersistenceStatus.PERSISTED
            assert returned_idle.wait(WAIT)
    finally:
        h.close()
    dest, attempts, usage = h.inspect("burst-drained")
    assert set(dest) == {str(r.record_id) for r in [first, *backlog, routine, *important]}
    assert [row[1] for row in attempts[:3]] == [
        str(first.record_id),
        str(first.record_id),
        str(routine.record_id),
    ]
    assert usage.pending == 0
    assert sum(label == "destination.open" for label, _ in h.entries()) == 1
    assert h.open_attempts == 1


def _lifecycle() -> None:
    h = PersistentRun(staging=1)
    entered, release = h.barrier()

    def block() -> None:
        entered.set()
        assert release.wait(WAIT * 2)

    h.before_destination = block
    try:
        first = submit(h.logger)
        assert h.workers.start() and entered.wait(WAIT)
        h.fault = "ordinary"
        staged = submit(h.logger, index=2)
        routine = submit(h.logger, ROUTINE)
        until(lambda: h.scheduled_state().journal_retry_at == 110)
        old_admission = h.admission
        h.workers.request_stop()
        until(lambda: h.workers.state().journal.finished)
        wait = h.workers.wait_terminated(0.03)
        assert not wait.terminated and not wait.failed
        assert h.workers.state().unresolved_volatile
        assert h.workers.state().coordinator.staged == (staged.record_id,)
        assert not h.workers.start() and h.deliveries() == 1
        assert not any(label == "destination.close" for label, _ in h.entries())
        assert first.confirm(timeout=0).journal_committed
        assert routine.confirm(timeout=0).status is PersistenceStatus.PENDING
        release.set()
    finally:
        h.close()
    assert old_admission.snapshot().routine_pending == 1
    committed, _, usage = h.inspect("terminated-undrained")
    assert usage.pending == 1 and set(committed) == {str(first.record_id)}
    h.clear.set()
    h.before_destination = lambda: None
    h.new_instance()
    try:
        assert h.workers.start()
        until(lambda: h.counts(Metric.RETIRED) == 1)
    finally:
        h.close()
    committed, attempts, usage = h.inspect("authorized-new-instance")
    assert usage.pending == 0 and set(committed) == {str(first.record_id)}
    assert [row[2] for row in attempts] == ["confirmed_new", "confirmed_existing"]

    h = PersistentRun()
    h.fault = "retirement-full"

    def cleanup_error() -> None:
        raise RuntimeError(CANARY)

    h.dest_cleanup = cleanup_error
    try:
        receipt = submit(h.logger)
        assert h.workers.start()
        until(lambda: h.scheduled_state().journal_retry_at == 110)
        assert h.workers.state().coordinator.retirement_pending == (receipt.record_id,)
    finally:
        h.close()
    assert h.workers.wait_terminated(0).failed
    assert h.workers.state().destination.cleanup_failed and CANARY not in repr(h.workers.state())
    committed, _, usage = h.inspect("cleanup-with-retirement-pending")
    assert usage.pending == 1 and set(committed) == {str(receipt.record_id)}
    h.dest_cleanup = lambda: None
    h.clear.set()
    h.new_instance()
    try:
        assert h.workers.start()
        until(lambda: h.counts(Metric.RETIRED) == 1)
    finally:
        h.close()
    assert not h.workers.wait_terminated(0).failed
    committed, attempts, usage = h.inspect("retirement-reconciled")
    assert usage.pending == 0 and set(committed) == {str(receipt.record_id)}
    assert [row[2] for row in attempts] == ["confirmed_new", "confirmed_existing"]


def _permanent() -> None:
    h = PersistentRun()
    receipt = submit(h.logger)
    entry = h.admission.take()
    assert entry is not None
    other = replace(entry.record, message=CANARY)
    assert h.admission.admit(entry) is AdmissionOutcome.ACCEPTED
    with h.persistent_destination() as destination:
        seed = DeliveryRequest(uuid4(), (other,), 1000)
        assert destination.persist(seed).records[0].status is DeliveryStatus.CONFIRMED
    try:
        assert h.workers.start()
        until(lambda: h.scheduled_state().destination_degraded)
        h.advance(500)
        later = submit(h.logger, index=2)
        assert later.confirm(timeout=WAIT).journal_committed
        assert h.counts(Metric.CONFLICT) == 1 and h.counts(Metric.RETIRED) == 0
        assert CANARY not in repr(h.workers.state())
    finally:
        h.close()
    dest, attempts, usage = h.inspect("permanent-destination")
    assert dest == {str(receipt.record_id): wire(other)}
    assert usage.pending == 2 and [row[2] for row in attempts] == ["confirmed_new", "conflict"]
    with closing(sqlite3.connect(h.config.path)) as db, db:
        db.execute(
            "UPDATE pending SET digest=? WHERE record_id=?", (bytes(32), str(receipt.record_id))
        )

    h.new_instance()
    try:
        assert h.workers.start()
        until(lambda: h.scheduled_state().journal_degraded == JournalFailure.RECORD_INTEGRITY)
        h.advance(1000)
        routine = submit(h.logger, ROUTINE)
        assert routine.confirm(timeout=WAIT).status is PersistenceStatus.PERSISTED
        assert h.counts(Metric.RETIRED) == 0
    finally:
        h.close()
    with closing(sqlite3.connect(h.config.path)) as db:
        assert db.execute(
            "SELECT digest FROM pending WHERE record_id=?", (str(receipt.record_id),)
        ).fetchone() == (bytes(32),)
    dest, attempts, usage = h.inspect("record-integrity")
    assert usage.pending == 2
    assert set(dest) == {str(receipt.record_id), str(routine.record_id)}
    assert len(attempts) == 3


CASES = {
    "outage": _outage,
    "combined-orders": _combined_orders,
    "pressure": _pressure,
    "burst-recovery": _burst_recovery,
    "lifecycle": _lifecycle,
    "permanent": _permanent,
}


@pytest.mark.parametrize("case", CASES)
def test_lc4_combined_failures(tmp_path: Path, case: str) -> None:
    run_logging_case(tmp_path, "test_diagnostic_combined_failures", case)


if __name__ == "__main__":

    def scenario() -> None:
        name = sys.argv[1]
        set_stage(name)
        CASES[name]()

    run_scenario(scenario)
