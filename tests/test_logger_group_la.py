"""Architect-approved Group L-A producer-contract acceptance cases."""

import io
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Condition, Event, Thread, current_thread
from threading import enumerate as active_threads
from time import monotonic
from typing import Any, cast
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from test_support.logging_scope import run_logging_case
from test_support.scope import run_scenario, set_stage

from telemetryhub.application import Application
from telemetryhub.infrastructure.diagnostic_admission import (
    AdmissionOutcome,
    DiagnosticAdmission,
    PendingDiagnostic,
    VolatileAdmission,
)
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger, StreamSink
from telemetryhub.operational_logging import (
    ConfirmationOutcome,
    JSONValue,
    PersistenceAcknowledgement,
    PersistenceStatus,
    Reliability,
    Severity,
    SubmissionOutcome,
    SubmissionReceipt,
)

START = datetime(2026, 1, 5, 4, 3, 2, 17, tzinfo=timezone(timedelta(hours=-7)))


def build(
    capacity: int = 4, reserve: int = 1
) -> tuple[VolatileAdmission, OperationalDiagnosticLogger]:
    pool = VolatileAdmission(capacity=capacity, important_reserve=reserve)
    return pool, OperationalDiagnosticLogger(admission=pool, clock=lambda: START)


def submit(
    logger: OperationalDiagnosticLogger,
    severity: Severity = Severity.INFO,
    reliability: Reliability = Reliability.ROUTINE,
    **fields: Any,
) -> SubmissionReceipt:
    options: dict[str, Any] = {
        "event": "synthetic.work",
        "component": "verify",
        "message": "Safe report",
    }
    options.update(fields)
    return logger.submit(severity, reliability=reliability, **options)


def take(pool: VolatileAdmission) -> PendingDiagnostic:
    entry = pool.take()
    assert entry is not None
    return entry


def test_la01_exact_classifications_and_independence() -> None:
    assert {name: member.value for name, member in Severity.__members__.items()} == {
        "DEBUG": 10,
        "INFO": 20,
        "WARNING": 30,
        "ERROR": 40,
        "CRITICAL": 50,
    }
    assert set(Reliability.__members__) == {"ROUTINE", "IMPORTANT"}
    pool, log = build()
    for severity, reliability in [
        (Severity.CRITICAL, Reliability.ROUTINE),
        (Severity.DEBUG, Reliability.IMPORTANT),
    ]:
        assert submit(log, severity, reliability).outcome is SubmissionOutcome.ACCEPTED
        record = take(pool).record
        assert record.severity is severity and record.reliability is reliability


@pytest.mark.parametrize(
    ("severity", "reliability"),
    [(20, Reliability.ROUTINE), (True, Reliability.ROUTINE), (Severity.ERROR, "important")],
)
def test_la01_invalid_classifications_are_not_admitted(severity: Any, reliability: Any) -> None:
    pool, log = build()
    assert submit(log, severity, reliability).outcome is SubmissionOutcome.FAILED
    assert pool.take() is None


def test_la02_prepares_utc_identity_context_and_exception() -> None:
    pool, _ = build()
    logger = OperationalDiagnosticLogger(
        admission=pool,
        clock=lambda: START,
        service_instance="instance-a",
        execution_node="node-b",
        software_revision="revision-c",
    )
    try:
        raise ValueError("opaque-synthetic-exception")
    except ValueError as error:
        line = error.__traceback__.tb_lineno if error.__traceback__ is not None else 0
        receipt = submit(
            logger,
            context={"samples": [1, False, None, 3.5, {"text": "safe value"}]},
            correlation_id="operation-1",
            exception=error,
            exception_details="Synthetic validation failed",
        )
    record = take(pool).record
    assert receipt.record_id == record.record_id
    assert record.timestamp == "2026-01-05T11:03:02.000017+00:00"
    assert (record.event, record.component, record.message) == (
        "synthetic.work",
        "verify",
        "Safe report",
    )
    assert (record.service_instance, record.execution_node, record.software_revision) == (
        "instance-a",
        "node-b",
        "revision-c",
    )
    assert record.correlation_id == "operation-1"
    assert record.context == {"samples": (1, False, None, 3.5, {"text": "safe value"})}
    info = record.exception
    assert info is not None and info.type == "ValueError"
    assert info.details == "Synthetic validation failed"
    assert info.stack == ((test_la02_prepares_utc_identity_context_and_exception.__name__, line),)
    assert "opaque-synthetic-exception" not in repr(record)
    assert submit(logger, exception_details="unused").outcome is SubmissionOutcome.ACCEPTED
    absent = take(pool).record
    assert absent.context is absent.correlation_id is absent.exception is None


@pytest.mark.parametrize(
    "fields",
    [
        {"context": {"bad": (1, 2)}},
        {"context": {"bad": b"synthetic-payload"}},
        {"context": {"bad": float("nan")}},
        {"context": {1: "bad-key"}},
        {"context": {"password": object()}},
        {"context": ["wrong outer shape"]},
        {"message": object()},
        {"event": ""},
        {"component": "invalid\x00"},
        {"correlation_id": 123},
        {"exception": "not-an-exception"},
        {"exception_details": 123},
        {"request_confirmation": 1},
    ],
)
def test_la02_la11_malformed_or_unsupported_inputs_fail_without_admission(fields: dict) -> None:
    pool, log = build()
    receipt = submit(log, **fields)
    assert (receipt.outcome, receipt.record_id) == (SubmissionOutcome.FAILED, None)
    assert pool.take() is None


def test_la11_bad_clock_and_cycle_fail_without_capacity_loss() -> None:
    pool, logger = build()
    cycle: list[JSONValue] = []
    cycle.append(cycle)
    naive = OperationalDiagnosticLogger(admission=pool, clock=lambda: START.replace(tzinfo=None))
    assert submit(naive).outcome is SubmissionOutcome.FAILED
    assert submit(logger, context={"cycle": cycle}).outcome is SubmissionOutcome.FAILED
    assert pool.snapshot().pending == pool.snapshot().capacity_rejections == 0


def test_la03_identity_snapshot_and_replay_use_the_real_handoff() -> None:
    pool, logger = build()
    nested: dict[str, JSONValue] = {"value": 1}
    items: list[JSONValue] = [nested]
    metadata: dict[str, JSONValue] = {"items": items}
    first = submit(logger, correlation_id="same-operation", context=metadata)
    second = submit(logger, correlation_id="same-operation", context=metadata)
    nested["value"] = 2
    items.append("additional")
    metadata.clear()
    first_entry, second_entry = take(pool), take(pool)
    assert first.record_id != second.record_id
    for receipt, entry in [(first, first_entry), (second, second_entry)]:
        record = entry.record
        assert isinstance(record.record_id, UUID) and record.record_id.version == 4
        assert record.record_id == receipt.record_id and record.correlation_id == "same-operation"
        assert record.context == {"items": ({"value": 1},)}
        with pytest.raises(FrozenInstanceError):
            setattr(record, "message", "changed")
        with pytest.raises(FrozenInstanceError):
            setattr(receipt, "record_id", uuid4())
        context = cast(Any, record.context)
        with pytest.raises(TypeError):
            context["items"] = ()
        with pytest.raises(TypeError):
            context["items"][0]["value"] = 3
    target, _ = build()
    assert target.admit(first_entry) is AdmissionOutcome.ACCEPTED
    replayed = take(target)
    assert replayed.record is first_entry.record
    assert replayed.record.timestamp == START.astimezone(UTC).isoformat()
    assert replayed.record.record_id == first.record_id


def _receipt_outcomes_case() -> None:
    pool = VolatileAdmission(capacity=2, important_reserve=1)
    logger = OperationalDiagnosticLogger(admission=pool, routine_threshold=Severity.WARNING)
    filtered = submit(logger, Severity.INFO)
    failed = submit(logger, Severity.ERROR, context={"bad": float("inf")})
    accepted = submit(logger, Severity.ERROR)
    rejected = submit(logger, Severity.CRITICAL)
    important = submit(logger, Severity.DEBUG, Reliability.IMPORTANT)
    assert filtered.outcome is SubmissionOutcome.FILTERED
    assert failed.outcome is SubmissionOutcome.FAILED
    assert rejected.outcome is SubmissionOutcome.REJECTED
    assert filtered.record_id is failed.record_id is rejected.record_id is None
    assert accepted.outcome is important.outcome is SubmissionOutcome.ACCEPTED
    assert [take(pool).record.record_id, take(pool).record.record_id] == [
        accepted.record_id,
        important.record_id,
    ]
    assert pool.take() is None


def _acknowledgement_states_case() -> None:
    pool, logger = build()
    receipt = submit(logger, reliability=Reliability.IMPORTANT, request_confirmation=True)
    entry = take(pool)
    publisher = entry.acknowledgements
    assert publisher is not None
    assert receipt.confirm(timeout=0).status is PersistenceStatus.PENDING
    assert not publisher.publish(PersistenceAcknowledgement(uuid4(), PersistenceStatus.DURABLE))
    assert receipt.confirm(timeout=0).status is PersistenceStatus.PENDING
    for status in (
        PersistenceStatus.DURABLE,
        PersistenceStatus.UNCERTAIN,
        PersistenceStatus.PERSISTED,
        PersistenceStatus.LOST,
    ):
        assert publisher.publish(PersistenceAcknowledgement(entry.record.record_id, status))
        result = receipt.confirm(timeout=0)
        assert (result.record_id, result.outcome, result.status) == (
            entry.record.record_id,
            ConfirmationOutcome.OBSERVED,
            status,
        )


def test_la06_timeout_is_bounded_and_does_not_cancel_later_confirmation(tmp_path: Path) -> None:
    run_logging_case(tmp_path, "test_logger_group_la", "confirmation")


def _confirmation_case() -> None:
    set_stage("acknowledgement-states")
    _acknowledgement_states_case()
    set_stage("unavailable-and-failed-confirmation")
    _confirmation_failures_case()
    set_stage("confirmation-deadline")
    pool, logger = build()
    receipt = submit(logger, request_confirmation=True)
    for bad in [-1, True, "1", float("nan"), float("inf"), 10**500]:
        assert receipt.confirm(timeout=cast(Any, bad)).outcome is ConfirmationOutcome.INVALID_BUDGET

    budget = 0.15
    early_slack, scheduling_slack = 0.01, 0.35
    existing_threads = set(active_threads())
    with patch.object(
        Thread, "start", side_effect=AssertionError("confirmation started a worker")
    ) as spawn:
        start = monotonic()
        missing = receipt.confirm(timeout=budget)
        elapsed = monotonic() - start
        spawn.assert_not_called()
    assert budget - early_slack <= elapsed <= budget + scheduling_slack, (budget, elapsed)
    assert set(active_threads()) == existing_threads
    assert (missing.record_id, missing.outcome, missing.status) == (
        receipt.record_id,
        ConfirmationOutcome.TIMED_OUT,
        PersistenceStatus.PENDING,
    )
    print(f"timeout budget={budget:.3f}s elapsed={elapsed:.3f}s", flush=True)

    # A timed-out receipt neither removes the entry nor disables later publication.
    assert pool.snapshot().pending == 1
    entry = take(pool)
    publisher = entry.acknowledgements
    assert publisher is not None and entry.record.record_id == receipt.record_id

    set_stage("confirmation-waits-for-matching-evidence")
    waiting = Event()
    real_wait = Condition.wait
    with ThreadPoolExecutor(max_workers=1) as workers:
        waiter = workers.submit(current_thread).result(timeout=2)
        waiting_threads = set(active_threads())

        def observe_wait(condition: Condition, timeout: float | None = None) -> bool:
            if current_thread() is waiter and timeout is not None and timeout > 0:
                waiting.set()
            return real_wait(condition, timeout)

        # Publish only once the actual condition wait is entered. Its lock
        # prevents publication from overtaking registration of that wait.
        with (
            patch.object(Condition, "wait", observe_wait),
            patch.object(
                Thread, "start", side_effect=AssertionError("confirmation started a worker")
            ) as spawn,
        ):
            done = workers.submit(receipt.confirm, timeout=2.0)
            assert waiting.wait(1.5), "confirmation never entered a finite wait"
            assert not done.done(), "confirmation returned before matching evidence"
            assert publisher.publish(
                PersistenceAcknowledgement(entry.record.record_id, PersistenceStatus.DURABLE)
            )
            later = done.result(timeout=2)
            spawn.assert_not_called()
            assert set(active_threads()) == waiting_threads
    assert (later.record_id, later.outcome, later.status) == (
        receipt.record_id,
        ConfirmationOutcome.OBSERVED,
        PersistenceStatus.DURABLE,
    )
    assert receipt.confirm(timeout=0) == later
    print("matching evidence published after entry into the finite wait", flush=True)


def _confirmation_failures_case() -> None:
    pool, logger = build()
    receipt = submit(logger)
    assert receipt.confirm(timeout=0).outcome is ConfirmationOutcome.UNAVAILABLE
    assert take(pool).acknowledgements is None

    class BrokenConfirmation:
        def wait(self, timeout: float) -> Any:
            raise OSError("synthetic source failure")

    receipt = SubmissionReceipt(SubmissionOutcome.ACCEPTED, uuid4(), BrokenConfirmation())
    result = receipt.confirm(timeout=0.1)
    assert (result.record_id, result.outcome, result.status) == (
        receipt.record_id,
        ConfirmationOutcome.FAILED,
        None,
    )


def test_la07_stalled_consumer_is_supervised(tmp_path: Path) -> None:
    assert "bounded occupancy and no producer workers" in run_logging_case(
        tmp_path, "test_logger_group_la", "stall"
    )


def _stalled_consumer_case() -> None:
    pool, logger = build(capacity=3, reserve=1)
    entered, release = Event(), Event()

    class BlockingStream(io.StringIO):
        def write(self, s: str) -> int:
            entered.set()
            assert release.wait(5)
            return super().write(s)

    sink = StreamSink(BlockingStream())
    assert submit(logger).outcome is SubmissionOutcome.ACCEPTED

    def consume() -> None:
        entry = take(pool)
        sink.write(
            {
                "event": entry.record.event,
                "severity": entry.record.severity.name,
                "timestamp": entry.record.timestamp,
                "component": entry.record.component,
                "message": entry.record.message,
            }
        )

    with ThreadPoolExecutor(max_workers=1) as workers:
        done = workers.submit(consume)
        try:
            assert entered.wait(2)
            threads = set(active_threads())
            with patch.object(
                Thread, "start", side_effect=AssertionError("producer started a worker")
            ) as start:
                outcomes = [
                    submit(logger, reliability=Reliability.IMPORTANT).outcome for _ in range(128)
                ]
                start.assert_not_called()
            assert outcomes == [SubmissionOutcome.ACCEPTED] * 3 + [SubmissionOutcome.REJECTED] * 125
            assert pool.snapshot().pending == 3 and pool.snapshot().capacity_rejections == 125
            assert set(active_threads()) == threads and not done.done()
            print("bounded occupancy and no producer workers", flush=True)
        finally:
            release.set()
        done.result(timeout=2)


def test_la04_la08_la09_saturation_and_protected_capacity(tmp_path: Path) -> None:
    run_logging_case(tmp_path, "test_logger_group_la", "saturation")


def _saturation_case() -> None:
    set_stage("submission-outcomes-at-capacity")
    _receipt_outcomes_case()
    set_stage("inactive-consumer-exhaustion")
    _inactive_consumer_case()
    for capacity, reserve in [(1, 1), (3, 1), (4, 2)]:
        set_stage("protected-capacity", capacity=capacity, reserve=reserve)
        _protected_capacity_case(capacity, reserve)


def _inactive_consumer_case() -> None:
    pool, logger = build(capacity=3, reserve=1)
    accepted = [submit(logger, reliability=Reliability.IMPORTANT) for _ in range(3)]
    rejection = submit(logger, reliability=Reliability.IMPORTANT)
    assert rejection.outcome is SubmissionOutcome.REJECTED
    assert pool.snapshot().pending == 3 and pool.snapshot().capacity_rejections == 1
    assert take(pool).record.record_id == accepted[0].record_id
    new = submit(logger, reliability=Reliability.IMPORTANT)
    assert new.outcome is SubmissionOutcome.ACCEPTED
    assert [take(pool).record.record_id for _ in range(3)] == [
        accepted[1].record_id,
        accepted[2].record_id,
        new.record_id,
    ]
    assert pool.take() is None


def _protected_capacity_case(capacity: int, reserve: int) -> None:
    pool, logger = build(capacity, reserve)
    routine = [submit(logger) for _ in range(capacity - reserve)]
    assert all(r.outcome is SubmissionOutcome.ACCEPTED for r in routine)
    assert submit(logger).outcome is SubmissionOutcome.REJECTED
    important = [submit(logger, reliability=Reliability.IMPORTANT) for _ in range(reserve)]
    assert all(r.outcome is SubmissionOutcome.ACCEPTED for r in important)
    assert submit(logger, reliability=Reliability.IMPORTANT).outcome is SubmissionOutcome.REJECTED
    assert take(pool).record.record_id == (routine or important)[0].record_id
    after = submit(logger, reliability=Reliability.IMPORTANT)
    assert after.outcome is SubmissionOutcome.ACCEPTED
    assert [take(pool).record.record_id for _ in range(capacity)] == [
        r.record_id for r in (routine + important)[1:]
    ] + [after.record_id]
    assert pool.take() is None


@pytest.mark.parametrize(("capacity", "reserve"), [(0, 1), (2, 0), (2, 3), (True, 1), (2, 1.5)])
def test_la09_rejects_invalid_structural_capacity(capacity: Any, reserve: Any) -> None:
    with pytest.raises(ValueError):
        VolatileAdmission(capacity=capacity, important_reserve=reserve)


def test_la10_concurrent_admission_and_consumption_reconcile_receipts(tmp_path: Path) -> None:
    run_logging_case(tmp_path, "test_logger_group_la", "concurrent-admission")


def _concurrent_admission_case() -> None:
    set_stage("concurrent-admission-and-executor-cleanup")
    pool, logger = build(capacity=5, reserve=2)
    workers, rounds = 8, 12
    barrier = Barrier(workers + 1, timeout=4)
    consumed: list[PendingDiagnostic] = []

    def produce(index: int) -> list[SubmissionReceipt]:
        results = []
        for round_number in range(rounds):
            barrier.wait()
            kind = Reliability.ROUTINE if round_number == 0 or index < 5 else Reliability.IMPORTANT
            results.append(
                submit(logger, reliability=kind, correlation_id=f"{round_number}-{index}")
            )
            barrier.wait()
        return results

    def consume() -> None:
        for round_number in range(rounds):
            barrier.wait()
            if round_number:
                entry = pool.take()
                if entry is not None:
                    consumed.append(entry)
            barrier.wait()
            state = pool.snapshot()
            assert state.pending <= 5 and state.routine_pending <= 3

    with ThreadPoolExecutor(max_workers=workers + 1) as executor:
        jobs = [executor.submit(produce, i) for i in range(workers)]
        consumer = executor.submit(consume)
        batches = [job.result(timeout=10) for job in jobs]
        consumer.result(timeout=10)
    assert sum(batch[0].outcome is SubmissionOutcome.ACCEPTED for batch in batches) == 3
    while (entry := pool.take()) is not None:
        consumed.append(entry)
    receipts = [r for batch in batches for r in batch]
    accepted = [r.record_id for r in receipts if r.outcome is SubmissionOutcome.ACCEPTED]
    rejected = [r for r in receipts if r.outcome is SubmissionOutcome.REJECTED]
    assert len(accepted) + len(rejected) == workers * rounds
    assert len(accepted) == len(set(accepted)) == len(consumed)
    assert set(accepted) == {entry.record.record_id for entry in consumed}
    assert len(rejected) == pool.snapshot().capacity_rejections


def test_la12_sanitizes_before_real_admission_without_dropping_safe_fields() -> None:
    pool, logger = build()
    try:
        raise RuntimeError("opaque-exception-argument")
    except RuntimeError as exc:
        assert (
            submit(
                logger,
                message="password=synthetic-message",
                correlation_id="safe-operation",
                context={
                    "password": "synthetic-context",
                    "items": [{"Authorization": "synthetic-auth", "safe": "preserved"}],
                    "dsn_description": "opaque-synthetic-uri",
                },
                exception=exc,
                exception_details="Bearer synthetic-details",
            ).outcome
            is SubmissionOutcome.ACCEPTED
        )
    record = take(pool).record
    assert record.message == "[REDACTED]" and record.correlation_id == "safe-operation"
    assert record.context == {
        "password": "[REDACTED]",
        "items": ({"Authorization": "[REDACTED]", "safe": "preserved"},),
        "dsn_description": "[REDACTED]",
    }
    assert record.exception is not None and record.exception.details == "[REDACTED]"
    assert record.exception.type == "RuntimeError"
    for canary in ["opaque-exception-argument", "synthetic-context", "synthetic-auth", __file__]:
        assert canary not in repr(record)


@pytest.mark.parametrize("failure", [OSError("synthetic"), KeyboardInterrupt()])
def test_la13_application_preserves_service_outcomes_and_process_control(
    failure: BaseException,
) -> None:
    original = LookupError("service failure")
    actions: list[str] = []

    class Boundary:
        def run(self) -> None:
            try:
                actions.append("started")
                raise original
            finally:
                actions.append("cleanup")

    class FailingLogger:
        def submit(self, *args: Any, **kwargs: Any) -> SubmissionReceipt:
            raise failure

        emit = submit

    app = Application(boundary=Boundary(), logger=FailingLogger())
    if isinstance(failure, Exception):
        with pytest.raises(LookupError) as raised:
            app.run()
        assert raised.value is original and actions == ["started", "cleanup"]
    else:
        with pytest.raises(KeyboardInterrupt):
            app.run()
        assert actions == []


def test_la14_admission_substitution_and_process_control() -> None:
    admitted = []

    class AlternateAdmission:
        def admit(self, entry: PendingDiagnostic) -> AdmissionOutcome:
            admitted.append(entry)
            return AdmissionOutcome.ACCEPTED

    port: DiagnosticAdmission = AlternateAdmission()
    logger = OperationalDiagnosticLogger(admission=port)
    receipt = submit(logger, request_confirmation=True)
    assert len(admitted) == 1 and admitted[0].record.record_id == receipt.record_id
    publisher = admitted[0].acknowledgements
    assert publisher is not None and receipt.record_id is not None
    assert publisher.publish(
        PersistenceAcknowledgement(receipt.record_id, PersistenceStatus.DURABLE)
    )
    assert receipt.confirm(timeout=0).status is PersistenceStatus.DURABLE

    class FaultyAdmission:
        def __init__(self, error: BaseException) -> None:
            self.error = error

        def admit(self, entry: PendingDiagnostic) -> AdmissionOutcome:
            raise self.error

    broken = OperationalDiagnosticLogger(admission=FaultyAdmission(OSError("synthetic")))
    failed = submit(broken)
    assert failed.outcome is SubmissionOutcome.FAILED and failed.record_id is None
    stopped = OperationalDiagnosticLogger(admission=FaultyAdmission(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        submit(stopped)


def test_la14_hardened_import_does_not_discover_infrastructure() -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import builtins, importlib.abc, io, logging, os, pathlib, socket, sys, threading
def forbidden(*args, **kwargs):
    raise AssertionError("diagnostic infrastructure was discovered or opened")
class RejectDriver(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith(("psycopg", "telemetryhub.infrastructure.postgres")):
            forbidden()
sys.meta_path.insert(0, RejectDriver())
before = len(threading.enumerate())
builtins.open = io.open = os.open = pathlib.Path.open = forbidden
socket.socket = socket.create_connection = forbidden
os.getenv = type(os.environ).__getitem__ = forbidden
logging.basicConfig = forbidden
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger
from telemetryhub.infrastructure.diagnostic_admission import VolatileAdmission
OperationalDiagnosticLogger(admission=VolatileAdmission(capacity=2, important_reserve=1))
assert len(threading.enumerate()) == before
""",
        ],
        check=True,
        timeout=10,
    )


if __name__ == "__main__":
    cases = {
        "stall": _stalled_consumer_case,
        "confirmation": _confirmation_case,
        "saturation": _saturation_case,
        "concurrent-admission": _concurrent_admission_case,
    }
    run_scenario(cases[sys.argv[1]])
