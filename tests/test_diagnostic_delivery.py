"""L-C1 acceptance: real admission and SQLite, inspectable synchronous destination."""

import gc
import math
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4
from weakref import ref

import pytest
from test_support.logging_scope import run_logging_case
from test_support.scope import run_scenario, scope_directory, set_stage

from telemetryhub.config import DiagnosticJournalConfig
from telemetryhub.diagnostic_delivery import (
    DeliveryOutcome,
    DeliveryRequest,
    DeliveryStatus,
    DiagnosticDestination,
    ExecutionFailure,
    RecordOutcome,
)
from telemetryhub.diagnostic_journal import JournalError, JournalFailure, JournalUsage
from telemetryhub.infrastructure.diagnostic_admission import (
    AdmissionOutcome,
    PendingDiagnostic,
    VolatileAdmission,
)
from telemetryhub.infrastructure.diagnostic_delivery import (
    DeliveryCoordinator,
    DestinationExecutor,
    Metric,
)
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger
from telemetryhub.infrastructure.sqlite_diagnostic_journal import SQLiteDiagnosticJournal
from telemetryhub.operational_logging import (
    PersistenceStatus,
    PreparedDiagnostic,
    Reliability,
    Severity,
    SubmissionOutcome,
    SubmissionReceipt,
)

DEADLINE = 100.0


class Destination:
    """Independent committed state. Confirmation always comes from that state."""

    def __init__(self) -> None:
        self.committed: dict[object, PreparedDiagnostic] = {}
        self.attempts: list[DeliveryRequest] = []
        self.responses: tuple[DeliveryStatus | None, ...] = ()

    def persist(self, request: DeliveryRequest) -> DeliveryOutcome:
        self.attempts.append(request)
        results = []
        for index, record in enumerate(request.records):
            status = self.responses[index] if self.responses else DeliveryStatus.CONFIRMED
            previous = self.committed.get(record.record_id)
            if previous is not None and previous != record:
                status = DeliveryStatus.CONFLICT
            if status is None:
                continue
            if status is DeliveryStatus.CONFIRMED:
                self.committed.setdefault(record.record_id, record)
                results.append(
                    RecordOutcome(record.record_id, status, self.committed[record.record_id])
                )
            else:
                results.append(RecordOutcome(record.record_id, status))
        return DeliveryOutcome(request.attempt_id, tuple(results))


class Owner:
    def __init__(self, path: Path, *, capacity: int = 8) -> None:
        config = DiagnosticJournalConfig(path, capacity, 50_000, 5)
        self.journal = SQLiteDiagnosticJournal.provision(config)
        self.config = replace(config, expected_identity=self.journal.identity)
        self.unavailable = False

    def borrow(self) -> SQLiteDiagnosticJournal:
        if self.unavailable:
            raise JournalError(JournalFailure.UNAVAILABLE)
        return self.journal

    def reopen(self) -> None:
        self.journal.close()
        self.journal = SQLiteDiagnosticJournal.reopen(self.config)


@contextmanager
def case(*, capacity: int = 8, batch: int = 4, staging: int = 2):
    directory = scope_directory()
    assert directory is not None
    owner = Owner(directory / "journal.sqlite", capacity=capacity)
    try:
        pool = VolatileAdmission(capacity=10, important_reserve=2)
        logger = OperationalDiagnosticLogger(
            admission=pool,
            clock=lambda: datetime(2026, 1, 3, 0, 0, 0, tzinfo=UTC),
            service_instance="synthetic",
        )
        coordinator = DeliveryCoordinator(
            admission=pool,
            journal=owner.borrow,
            staging_limit=staging,
            delivery_limit=batch,
        )
        destination = Destination()
        executor = DestinationExecutor(destination, limit=batch, clock=lambda: 5.0)
        yield owner, pool, logger, coordinator, destination, executor
    finally:
        owner.journal.close()


def submit(
    logger: OperationalDiagnosticLogger, kind=Reliability.IMPORTANT, index: int = 1
) -> SubmissionReceipt:
    receipt = logger.submit(
        Severity.INFO,
        reliability=kind,
        event="synthetic.observation",
        component="verify",
        message=f"Safe observation {index}",
        correlation_id="op-2",
        context={"index": [index, {"nested": True}]},
        request_confirmation=True,
    )
    assert receipt.outcome is SubmissionOutcome.ACCEPTED and receipt.record_id is not None
    return receipt


def pending_item(owner: Owner, receipt: SubmissionReceipt) -> PreparedDiagnostic:
    assert receipt.record_id is not None
    item = owner.journal.inspect(receipt.record_id)
    assert item is not None
    return item.record


def stage(coordinator: DeliveryCoordinator, count: int) -> None:
    assert coordinator.acquire_important() == count
    assert coordinator.retain_staged() == count


def _healthy() -> None:
    with case() as (owner, pool, logger, coordinator, destination, executor):
        routine = submit(logger, Reliability.ROUTINE, 7)
        important = submit(logger, index=8)
        assert coordinator.acquire_important() == 1
        assert pool.snapshot().routine_pending == 1
        assert important.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert coordinator.prepare_important(deadline=DEADLINE) is None
        assert coordinator.retain_staged() == 1
        assert important.confirm(timeout=0).journal_committed
        stored = pending_item(owner, important)
        assert stored.message == "Safe observation 8" and stored.context == {
            "index": (8, {"nested": True})
        }
        assert (
            stored.timestamp == "2026-01-03T00:00:00+00:00"
            and stored.service_instance == "synthetic"
        )
        request = coordinator.prepare_important(deadline=DEADLINE)
        assert request is not None and request.records == (stored,)
        assert request.attempt_id != important.record_id
        assert coordinator.prepare_routine(deadline=DEADLINE) is None
        with pytest.raises(FrozenInstanceError):
            setattr(request, "records", ())
        before = coordinator.state()
        outcome = executor.execute(request)
        assert destination.committed == {stored.record_id: stored}
        recovered = owner.journal.inspect(stored.record_id)
        assert recovered is not None and recovered.record == stored
        assert before == coordinator.state()
        assert important.confirm(timeout=0).status is PersistenceStatus.DURABLE
        with pytest.raises(FrozenInstanceError):
            setattr(outcome, "records", ())
        assert coordinator.apply_outcome(outcome)
        assert owner.journal.usage() == JournalUsage(0, 0)
        assert coordinator.state().counts[Metric.RETIRED] == 1
        assert important.confirm(timeout=0).status is PersistenceStatus.DURABLE
        direct = coordinator.prepare_routine(deadline=DEADLINE)
        assert direct is not None and direct.records[0].record_id == routine.record_id
        assert coordinator.apply_outcome(executor.execute(direct))
        report = routine.confirm(timeout=0)
        assert report.status is PersistenceStatus.PERSISTED
        assert not report.journal_committed and not report.journal_retired


def _contracts() -> None:
    with case() as (owner, _, logger, coordinator, destination, executor):
        submit(logger)
        stage(coordinator, 1)
        first = coordinator.prepare_important(deadline=DEADLINE)
        assert first is not None
        item = first.records[0]
        with pytest.raises(ValueError):
            DeliveryRequest(uuid4(), (item, item), DEADLINE)
        with pytest.raises(ValueError):
            DeliveryRequest(uuid4(), (item,), math.inf)
        empty = DeliveryRequest(uuid4(), (), DEADLINE)
        assert executor.execute(empty).records == () and not destination.attempts
        oversized = DeliveryRequest(
            uuid4(), tuple(replace(item, record_id=uuid4()) for _ in range(5)), DEADLINE
        )
        with pytest.raises(ValueError):
            executor.execute(oversized)
        assert not destination.attempts
        assert coordinator.abandon_attempt(first.attempt_id)
        second = coordinator.prepare_important(deadline=DEADLINE)
        assert (
            second is not None
            and second.attempt_id != first.attempt_id
            and second.records == first.records
        )
        other: DiagnosticDestination = Destination()
        done = DestinationExecutor(other, limit=4, clock=lambda: 5).execute(second)
        assert coordinator.apply_outcome(done)

        submit(logger)
        stage(coordinator, 1)
        expired = coordinator.prepare_important(deadline=4.0)
        assert expired is not None and coordinator.apply_outcome(executor.execute(expired))
        assert owner.journal.usage().pending == 1 and not destination.attempts
        assert coordinator.state().counts[Metric.DESTINATION_FAILURE] == 1


def _staging_and_capacity() -> None:
    with case(capacity=1, staging=1) as (owner, pool, logger, coordinator, _, executor):
        first = submit(logger, index=1)
        stage(coordinator, 1)
        second = submit(logger, index=2)
        third = submit(logger, index=3)
        assert coordinator.acquire_important() == 1
        with patch.object(
            owner.journal, "retain_batch", side_effect=JournalError(JournalFailure.UNAVAILABLE)
        ):
            assert coordinator.retain_staged() == 0
        assert coordinator.state().staged == (second.record_id,)
        assert second.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert coordinator.acquire_important() == 0 and pool.snapshot().pending == 1
        assert coordinator.retain_staged() == 0
        failure = coordinator.state().staging_failure
        assert failure is not None and failure.category == "capacity"
        assert pending_item(owner, first).message == "Safe observation 1"
        delivery = coordinator.prepare_important(deadline=DEADLINE)
        assert delivery is not None and coordinator.apply_outcome(executor.execute(delivery))
        assert coordinator.retain_staged() == 1
        assert second.confirm(timeout=0).journal_committed
        assert pending_item(owner, second).message == "Safe observation 2"
        assert third.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert coordinator.acquire_important() == 1
        with patch.object(
            owner.journal,
            "retain_batch",
            side_effect=JournalError(JournalFailure.CONFLICT, third.record_id),
        ):
            assert coordinator.retain_staged() == 0
        assert coordinator.acquire_important() == 0 and coordinator.state().staged == (
            third.record_id,
        )
        assert coordinator.retain_staged() == 0
        failure = coordinator.state().staging_failure
        assert failure is not None and failure.record_id == third.record_id
        assert coordinator.state().counts[Metric.CONFLICT] == 1
        assert coordinator.prepare_important(deadline=DEADLINE) is not None


def _journal_uncertainty() -> None:
    with case() as (owner, _, logger, coordinator, _, _):
        first, second = submit(logger, index=1), submit(logger, index=2)
        assert coordinator.acquire_important() == 2
        retain = owner.journal.retain_batch

        def fail_after_real_commit(records):
            retain(records)
            raise JournalError(JournalFailure.UNCERTAIN)

        with patch.object(owner.journal, "retain_batch", side_effect=fail_after_real_commit):
            assert coordinator.retain_staged() == 0
        assert coordinator.state().staged == (first.record_id, second.record_id)
        assert first.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert owner.journal.usage().pending == 2
        assert coordinator.prepare_important(deadline=DEADLINE) is None
        assert coordinator.retain_staged() == 0  # Explicit reconciliation is required.
        owner.unavailable = True
        assert coordinator.reconcile_staged() == 0
        assert coordinator.state().staged == (first.record_id, second.record_id)
        owner.unavailable = False
        owner.reopen()
        actual_reconcile = owner.journal.reconcile

        def fail_second(observation):
            if observation.record_id == second.record_id:
                raise JournalError(JournalFailure.UNCERTAIN)
            return actual_reconcile(observation)

        with patch.object(owner.journal, "reconcile", side_effect=fail_second) as reconcile:
            assert coordinator.reconcile_staged() == 1 and reconcile.call_count == 2
        assert first.confirm(timeout=0).journal_committed
        assert second.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert coordinator.state().staged == (second.record_id,)
        assert coordinator.retain_staged() == 0
        assert coordinator.reconcile_staged() == 1
        assert coordinator.state().staged == ()
        assert (
            first.confirm(timeout=0).journal_committed
            and second.confirm(timeout=0).journal_committed
        )
        assert owner.journal.usage().pending == 2
        assert pending_item(owner, second).message == "Safe observation 2"

        absent = submit(logger, index=3)
        assert coordinator.acquire_important() == 1
        with patch.object(
            owner.journal, "retain_batch", side_effect=JournalError(JournalFailure.UNCERTAIN)
        ):
            assert coordinator.retain_staged() == 0
        assert coordinator.reconcile_staged() == 0
        assert coordinator.state().staged == (absent.record_id,)
        assert coordinator.retain_staged() == 1 and absent.confirm(timeout=0).journal_committed


def _idempotent_replay() -> None:
    with case() as (owner, _, logger, coordinator, destination, executor):
        receipt = submit(logger)
        stage(coordinator, 1)
        first = coordinator.prepare_important(deadline=DEADLINE)
        assert first is not None

        def save_then_lose(batch):
            original(batch)
            raise TimeoutError("synthetic credential canary")

        original = destination.persist
        with patch.object(destination, "persist", side_effect=save_then_lose):
            outcome = executor.execute(first)
        assert coordinator.apply_outcome(outcome)
        assert coordinator.state().counts[Metric.DESTINATION_UNCERTAIN] == 1
        assert "credential canary" not in repr(coordinator.state())
        assert owner.journal.usage().pending == 1
        second = coordinator.prepare_important(deadline=DEADLINE)
        assert (
            second is not None
            and second.attempt_id != first.attempt_id
            and second.records == first.records
        )
        assert coordinator.apply_outcome(executor.execute(second))
        assert list(destination.committed.values()) == list(first.records)
        assert owner.journal.usage().pending == 0
        assert receipt.confirm(timeout=0).journal_committed


def _partial() -> None:
    with case(batch=5, staging=5) as (owner, _, logger, coordinator, destination, executor):
        receipts = [submit(logger, index=i) for i in range(5)]
        stage(coordinator, 5)
        batch = coordinator.prepare_important(deadline=DEADLINE)
        assert batch is not None
        first, *remaining = batch.records
        conflict = remaining[-1]
        destination.committed[conflict.record_id] = replace(
            conflict, message="different safe content"
        )
        destination.responses = (
            DeliveryStatus.CONFIRMED,
            DeliveryStatus.TRANSIENT_FAILURE,
            DeliveryStatus.UNCERTAIN,
            None,
            DeliveryStatus.CONFIRMED,
        )
        assert coordinator.apply_outcome(executor.execute(batch))
        assert owner.journal.inspect(first.record_id) is None
        assert [entry.record for entry in owner.journal.pending(limit=5)] == remaining
        assert destination.committed[first.record_id] == first
        counts = coordinator.state().counts
        assert [
            counts[m]
            for m in (
                Metric.DOWNSTREAM_CONFIRMED,
                Metric.DESTINATION_FAILURE,
                Metric.DESTINATION_UNCERTAIN,
                Metric.CONFLICT,
                Metric.RETIRED,
            )
        ] == [1, 1, 2, 1, 1]
        assert all(r.confirm(timeout=0).journal_committed for r in receipts)
        assert coordinator.state().issues[-1].record_id == conflict.record_id


def _malformed() -> None:
    with case() as (owner, _, logger, coordinator, destination, executor):
        first, second = submit(logger, index=1), submit(logger, index=2)
        stage(coordinator, 2)

        def prepare():
            request = coordinator.prepare_important(deadline=DEADLINE)
            assert request is not None
            return request

        current = prepare()
        stale = DeliveryOutcome(uuid4())
        assert not coordinator.apply_outcome(stale)
        assert coordinator.state().attempt_id == current.attempt_id
        for flaw in ("unknown", "duplicate", "enum", "wrong-content", "absent-proof", "wrong-id"):
            one, two = current.records
            valid = RecordOutcome(one.record_id, DeliveryStatus.CONFIRMED, one)
            missing = {
                "unknown": RecordOutcome(uuid4(), DeliveryStatus.TRANSIENT_FAILURE),
                "duplicate": valid,
                "enum": RecordOutcome(two.record_id, cast(Any, "confirmed")),
                "wrong-content": RecordOutcome(
                    two.record_id,
                    DeliveryStatus.CONFIRMED,
                    replace(two, context={"index": (2, {"nested": 1})}),
                ),
                "absent-proof": RecordOutcome(two.record_id, DeliveryStatus.CONFIRMED),
                "wrong-id": RecordOutcome(two.record_id, DeliveryStatus.CONFIRMED, one),
            }[flaw]
            assert not coordinator.apply_outcome(
                DeliveryOutcome(current.attempt_id, (valid, missing))
            )
            assert owner.journal.usage().pending == 2
            current = prepare()
        fabricated = DeliveryOutcome(current.attempt_id, failure=cast(Any, "deadline"))
        assert not coordinator.apply_outcome(fabricated)
        assert owner.journal.usage().pending == 2
        current = prepare()
        good = executor.execute(current)
        assert coordinator.apply_outcome(good)
        assert not coordinator.apply_outcome(good)
        assert coordinator.state().counts[Metric.DOWNSTREAM_CONFIRMED] == 2
        assert coordinator.state().counts[Metric.RETIRED] == 2
        assert coordinator.state().counts[Metric.INVALID_OUTCOME] == 9
        assert (
            first.confirm(timeout=0).status
            is second.confirm(timeout=0).status
            is PersistenceStatus.DURABLE
        )


def _retirement() -> None:
    with case() as (owner, _, logger, coordinator, destination, executor):
        for after_commit in (False, True):
            receipt = submit(logger, index=int(after_commit))
            stage(coordinator, 1)
            request = coordinator.prepare_important(deadline=DEADLINE)
            assert request is not None
            response = executor.execute(request)
            original = owner.journal.retire
            captured = []

            def fail(record_id, evidence):
                captured.append(evidence)
                if after_commit:
                    original(record_id, evidence)
                raise JournalError(JournalFailure.UNCERTAIN)

            with patch.object(owner.journal, "retire", side_effect=fail):
                assert coordinator.apply_outcome(response)
            assert captured[0].status is PersistenceStatus.PERSISTED
            assert coordinator.state().retirement_pending == (receipt.record_id,)
            assert coordinator.prepare_routine(deadline=DEADLINE) is None
            assert coordinator.state().counts[Metric.RETIRED] == int(after_commit)
            assert owner.journal.usage().pending == int(not after_commit)
            owner.unavailable = True
            assert coordinator.reconcile_retirement() == 0
            assert coordinator.state().retirement_pending == (receipt.record_id,)
            owner.unavailable = False
            assert coordinator.reconcile_retirement() == 1
            assert coordinator.state().retirement_pending == ()
            assert owner.journal.usage().pending == 0
        assert len(destination.attempts) == 2 and len(destination.committed) == 2

        unknown = submit(logger, index=5)
        stage(coordinator, 1)
        request = coordinator.prepare_important(deadline=DEADLINE)
        assert request is not None
        with (
            patch.object(owner.journal, "reconcile", return_value=None),
            patch.object(owner.journal, "retire") as retire,
        ):
            assert coordinator.apply_outcome(executor.execute(request))
            assert coordinator.reconcile_retirement() == 0
            retire.assert_not_called()
        assert coordinator.state().retirement_pending == (unknown.record_id,)
        assert coordinator.state().counts[Metric.RETIRED] == 2
        another = submit(logger, index=6)
        stage(coordinator, 1)
        assert another.confirm(timeout=0).journal_committed
        assert coordinator.state().retirement_pending == (unknown.record_id,)
        assert owner.journal.usage().pending == 2 and len(destination.attempts) == 3


def _routine() -> None:
    with case() as (owner, pool, logger, coordinator, destination, executor):
        receipts = [submit(logger, Reliability.ROUTINE, i) for i in range(4)]
        destination.responses = (
            DeliveryStatus.CONFIRMED,
            DeliveryStatus.TRANSIENT_FAILURE,
            DeliveryStatus.UNCERTAIN,
            DeliveryStatus.CONFLICT,
        )
        request = coordinator.prepare_routine(deadline=DEADLINE)
        assert request is not None and coordinator.apply_outcome(executor.execute(request))
        assert pool.snapshot().pending == 0 and owner.journal.usage() == JournalUsage(0, 0)
        assert coordinator.prepare_routine(deadline=DEADLINE) is None
        assert coordinator.state().attempt_id is None
        counts = coordinator.state().counts
        assert counts[Metric.ROUTINE_DISCARDED] == 2 and counts[Metric.DESTINATION_UNCERTAIN] == 1
        assert counts[Metric.DOWNSTREAM_CONFIRMED] == 1 and counts[Metric.CONFLICT] == 1
        assert receipts[0].confirm(timeout=0).status is PersistenceStatus.PERSISTED
        assert receipts[1].confirm(timeout=0).status is PersistenceStatus.LOST
        assert receipts[2].confirm(timeout=0).status is PersistenceStatus.UNCERTAIN
        assert receipts[3].confirm(timeout=0).status is PersistenceStatus.LOST
        assert all(not r.confirm(timeout=0).journal_committed for r in receipts)
        assert list(destination.committed.values()) == [request.records[0]]


def _routine_discard_evidence() -> None:
    with case() as (owner, _, logger, coordinator, destination, executor):
        expired = submit(logger, Reliability.ROUTINE)
        unrelated = submit(logger)
        request = coordinator.prepare_routine(deadline=4.0)
        assert request is not None
        report = executor.execute(request)
        assert not destination.attempts
        assert coordinator.apply_outcome(report)
        assert expired.confirm(timeout=0).status is PersistenceStatus.LOST
        assert not coordinator.apply_outcome(report)
        assert coordinator.state().counts[Metric.ROUTINE_DISCARDED] == 1

        for report_kind in ("missing", "malformed", "adapter-deadline"):
            receipt = submit(logger, Reliability.ROUTINE)
            request = coordinator.prepare_routine(deadline=DEADLINE)
            assert request is not None
            if report_kind == "missing":
                assert coordinator.abandon_attempt(request.attempt_id)
            elif report_kind == "malformed":
                report = DeliveryOutcome(
                    request.attempt_id,
                    (RecordOutcome(uuid4(), DeliveryStatus.TRANSIENT_FAILURE),),
                )
                assert not coordinator.apply_outcome(report)
            else:
                with patch.object(
                    destination,
                    "persist",
                    return_value=DeliveryOutcome(
                        request.attempt_id, failure=ExecutionFailure.DEADLINE
                    ),
                ) as persist:
                    coordinator.apply_outcome(executor.execute(request))
                    persist.assert_called_once_with(request)
            result = receipt.confirm(timeout=0)
            assert result.status is PersistenceStatus.UNCERTAIN
            assert not result.journal_committed and not result.journal_retired
        result = expired.confirm(timeout=0)
        assert not result.journal_committed and not result.journal_retired
        assert unrelated.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert owner.journal.usage() == JournalUsage(0, 0)


def _real_staging_conflict() -> None:
    with case() as (owner, pool, logger, coordinator, destination, executor):
        first = submit(logger)
        stage(coordinator, 1)
        original = pending_item(owner, first)
        conflicting = replace(original, message="different safe observation")
        assert pool.admit(PendingDiagnostic(conflicting)) is AdmissionOutcome.ACCEPTED
        assert coordinator.acquire_important() == 1
        assert coordinator.retain_staged() == 0
        state = coordinator.state()
        assert state.staging_failure is not None and state.staging_failure.category == "conflict"
        assert state.staged == (original.record_id,)
        request = coordinator.prepare_important(deadline=DEADLINE)
        assert request is not None and coordinator.apply_outcome(executor.execute(request))
        assert destination.committed[original.record_id] == original
        assert coordinator.state().staged == (original.record_id,)
        assert coordinator.reconcile_staged() == 0
        assert coordinator.retain_staged() == 0 and coordinator.acquire_important() == 0


def _bounded() -> None:
    with case(staging=1, batch=1) as (owner, _, logger, coordinator, _, executor):
        for index in range(12):
            important = submit(logger, index=index)
            assert important._confirmation is not None
            channel = ref(important._confirmation)
            del important
            assert coordinator.acquire_important() == 1 and channel() is not None
            assert coordinator.retain_staged() == 1
            gc.collect()
            assert channel() is None
            request = coordinator.prepare_important(deadline=DEADLINE)
            assert request is not None and len(request.records) == 1
            assert coordinator.state().attempt_size == 1
            assert coordinator.apply_outcome(executor.execute(request))
        assert owner.journal.usage().pending == 0 and coordinator.state().staged == ()
        assert coordinator.state().attempt_id is None
        assert coordinator.state().counts[Metric.RETIRED] == 12


def test_lc1_import_safety_and_inert_construction() -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import importlib.abc, os, socket, sqlite3, sys, threading
def forbidden(*a, **k):
    raise AssertionError("unexpected construction or background work")
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.startswith(("psycopg", "telemetryhub.infrastructure.postgres", "asyncio")):
            forbidden()
sys.meta_path.insert(0,Guard())
socket.socket = sqlite3.connect = os.getenv = threading.Thread.start = forbidden
from telemetryhub.infrastructure.diagnostic_admission import AdmissionOutcome, PendingDiagnostic, VolatileAdmission
from telemetryhub.infrastructure.diagnostic_delivery import DeliveryCoordinator, DestinationExecutor
DeliveryCoordinator(admission=VolatileAdmission(capacity=2, important_reserve=1),
                    journal=forbidden, staging_limit=1, delivery_limit=1)
DestinationExecutor(object(),limit=1)
""",
        ],
        check=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    "name",
    [
        "healthy",
        "contracts",
        "staging-and-capacity",
        "journal-uncertainty",
        "idempotent-replay",
        "partial",
        "malformed",
        "retirement",
        "routine",
        "routine-discard-evidence",
        "bounded",
        "real-staging-conflict",
    ],
)
def test_lc1_owned_acceptance(tmp_path: Path, name: str) -> None:
    run_logging_case(tmp_path, "test_diagnostic_delivery", name)


if __name__ == "__main__":
    name = sys.argv[1]
    scenarios = {
        "healthy": _healthy,
        "contracts": _contracts,
        "staging-and-capacity": _staging_and_capacity,
        "journal-uncertainty": _journal_uncertainty,
        "idempotent-replay": _idempotent_replay,
        "partial": _partial,
        "malformed": _malformed,
        "retirement": _retirement,
        "routine": _routine,
        "routine-discard-evidence": _routine_discard_evidence,
        "bounded": _bounded,
        "real-staging-conflict": _real_staging_conflict,
    }

    def scenario():
        set_stage(name)
        scenarios[name]()

    run_scenario(scenario)
