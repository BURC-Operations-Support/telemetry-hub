"""L-C4.1 deliberate interruption at real diagnostic commitment boundaries."""

import json
import os
import signal
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from test_diagnostic_delivery import submit
from test_diagnostic_journal import record, settings
from test_diagnostic_workers import WAIT, until
from test_support.logging_scope import supervise_logging_case
from test_support.persistent_diagnostic_destination import (
    PersistentDestination,
    inspect_destination,
    provision_destination,
    wire,
)
from test_support.scope import atomic_json, run_scenario, scope_directory, set_stage, within_scope

from telemetryhub.config import (
    DiagnosticDeliveryConfig,
    DiagnosticJournalConfig,
    DiagnosticRetryConfig,
)
from telemetryhub.diagnostic_delivery import DeliveryRequest, DeliveryStatus
from telemetryhub.infrastructure.diagnostic_admission import AdmissionOutcome, VolatileAdmission
from telemetryhub.infrastructure.diagnostic_delivery import Metric
from telemetryhub.infrastructure.diagnostic_workers import DeliveryWorkers
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger
from telemetryhub.infrastructure.sqlite_diagnostic_journal import SQLiteDiagnosticJournal
from telemetryhub.operational_logging import PersistenceAcknowledgement, PersistenceStatus

MODULE = "test_diagnostic_restart"
HEALTHY = "healthy-restart"


class CrashJournal:
    """Test-only journal seam that stops the process inside a real transaction boundary."""

    def __init__(self, journal: SQLiteDiagnosticJournal, crash: Any, mode: str, scanned: Event):
        self.journal, self.crash, self.mode, self.scanned = journal, crash, mode, scanned

    def __getattr__(self, name: str) -> Any:
        return getattr(self.journal, name)

    def pending(self, **kwargs: Any):
        page = self.journal.pending(**kwargs)
        self.scanned.set()
        return page

    def retain_batch(self, records: Any):
        if self.mode == "before-journal":
            with patch.object(self.journal, "_commit", side_effect=self.crash):
                return self.journal.retain_batch(records)
        return self.journal.retain_batch(records)

    def retire(self, identity: UUID, evidence: PersistenceAcknowledgement):
        if self.mode not in ("before-retirement", "after-retirement", "partial"):
            return self.journal.retire(identity, evidence)
        assert evidence.status is PersistenceStatus.PERSISTED
        assert evidence.record_id == identity and evidence.journal_committed
        commit = self.journal._commit

        def stop() -> None:
            if self.mode != "before-retirement":
                commit()
            self.crash(retiring=str(identity))

        with patch.object(self.journal, "_commit", side_effect=stop):
            return self.journal.retire(identity, evidence)


def _child(mode: str) -> None:
    scope = scope_directory()
    assert scope is not None
    root = scope.parent
    plan = json.loads((root / "plan.json").read_text())
    config = replace(
        settings(root / "journal.sqlite", payload=100_000), expected_identity=UUID(plan["identity"])
    )
    admission = VolatileAdmission(capacity=6, important_reserve=1)
    logger = OperationalDiagnosticLogger(admission=admission)
    receipts = []
    originals = {}
    entries = []
    for index in range(plan["submit"]):
        receipt = submit(logger, index=index)
        entry = admission.take()
        assert entry is not None and entry.record.record_id == receipt.record_id
        originals[str(entry.record.record_id)] = wire(entry.record).decode()
        entries.append(entry)
        receipts.append(receipt)
    for entry in entries:
        assert admission.admit(entry) is AdmissionOutcome.ACCEPTED
    if originals:
        atomic_json(root / "originals.json", originals)

    def crash(**details: str) -> None:
        assert within_scope()
        statuses = [receipt.confirm(timeout=0).status.value for receipt in receipts]
        if mode == "before-journal":
            assert all(status == "pending" for status in statuses)
        elif receipts:
            assert all(status == "durable" for status in statuses)
        set_stage(mode, receipts=statuses, **details)
        # Only this supervisor-owned test controller is interrupted. The
        # explicit stage and independently verified return code identify it.
        os.kill(os.getpid(), signal.SIGKILL)

    scanned = Event()

    @contextmanager
    def reopen_journal() -> Iterator[Any]:
        with SQLiteDiagnosticJournal.reopen(config) as journal:
            assert journal.identity == config.expected_identity
            yield CrashJournal(journal, crash, mode, scanned)

    def policy(request: DeliveryRequest) -> tuple[DeliveryStatus, ...]:
        if mode == "partial":
            assert len(request.records) == 3
            return (
                DeliveryStatus.CONFIRMED,
                DeliveryStatus.TRANSIENT_FAILURE,
                DeliveryStatus.UNCERTAIN,
            )
        return (DeliveryStatus.CONFIRMED,) * len(request.records)

    @contextmanager
    def reopen_destination() -> Iterator[PersistentDestination]:
        with closing(
            sqlite3.connect((root / "destination.sqlite").as_uri() + "?mode=rw", uri=True)
        ) as db:
            yield PersistentDestination(
                db,
                policy=policy,
                before=crash if mode == "after-journal" else lambda: None,
                after=crash if mode == "after-destination" else lambda: None,
            )

    timing = DiagnosticRetryConfig(1, 4, 0)
    workers = DeliveryWorkers(
        admission=admission,
        journal_resource=reopen_journal,
        destination_resource=reopen_destination,
        staging_limit=3,
        delivery_limit=3 if mode in ("partial", HEALTHY) else 1,
        schedule=DiagnosticDeliveryConfig(timing, timing, 0, 10),
    )
    assert workers.start()
    if mode != HEALTHY:
        # The exact boundary callback ends the entire process. The existing
        # outer supervisor bounds this waiting state if a regression skips it.
        Event().wait()
        raise AssertionError("Interruption callback returned")
    try:
        assert scanned.wait(WAIT)
        until(lambda: workers.state().coordinator.counts[Metric.RETIRED] == plan["retire"])
    finally:
        workers.request_stop()
        result = workers.wait_terminated(WAIT)
        assert result.terminated and not result.failed
    state = workers.state().coordinator
    assert state.counts[Metric.JOURNAL_CONFIRMED] == 0
    assert state.attempt_id is None
    set_stage(HEALTHY, retired=state.counts[Metric.RETIRED], new_journal_commitments=0)


def _provision(
    root: Path, *, seed: bool = False
) -> tuple[DiagnosticJournalConfig, dict[str, bytes]]:
    previous: dict[str, bytes] = {}
    config = settings(root / "journal.sqlite", payload=100_000)
    with SQLiteDiagnosticJournal.provision(config) as journal:
        config = replace(config, expected_identity=journal.identity)
        if seed:
            retained = record(rich=True)
            assert journal.retain(retained).journal_committed
            previous[str(retained.record_id)] = wire(retained)
    provision_destination(root / "destination.sqlite")
    return config, previous


def _run(
    root: Path, config: DiagnosticJournalConfig, mode: str, *, submit: int = 0, retire: int = 0
):
    atomic_json(
        root / "plan.json",
        {"identity": str(config.expected_identity), "submit": submit, "retire": retire},
    )
    result = supervise_logging_case(root, MODULE, mode)
    assert result.cleanup_ok and result.stage["stage"] == mode, result
    if mode == HEALTHY:
        assert result.outcome == "success" and result.stage["details"] == {
            "retired": retire,
            "new_journal_commitments": 0,
        }
    else:
        assert result.outcome == "abnormal" and result.detail == {"returncode": -signal.SIGKILL}, (
            result
        )
        controller = json.loads((Path(result.artifacts) / "controller.json").read_text())
        assert result.stage["pid"] == controller["pid"]
    return result.stage["details"]


def _inspect(root: Path, config: DiagnosticJournalConfig, phase: str):
    with SQLiteDiagnosticJournal.reopen(config) as journal:
        records = journal.pending(limit=4)
        pending = {str(entry.record.record_id): wire(entry.record) for entry in records}
        usage = journal.usage()
        assert usage.pending == len(pending)
        assert usage.payload_bytes == sum(map(len, pending.values()))
    persisted, attempts = inspect_destination(root / "destination.sqlite")
    atomic_json(
        root / f"inspection-{phase}.json",
        {
            "pending": {key: value.decode() for key, value in pending.items()},
            "destination": {key: value.decode() for key, value in persisted.items()},
            "attempts": attempts,
            "pending_count": usage.pending,
            "payload_bytes": usage.payload_bytes,
        },
    )
    return pending, persisted, attempts


@pytest.mark.parametrize(
    "mode",
    (
        "before-journal",
        "after-journal",
        "after-destination",
        "before-retirement",
        "after-retirement",
        "partial",
    ),
)
def test_lc4_process_restart(tmp_path: Path, mode: str) -> None:
    config, previous = _provision(tmp_path, seed=mode == "before-journal")
    count = 3 if mode == "partial" else 2 if mode == "before-retirement" else 1
    stage = _run(tmp_path, config, mode, submit=count)
    submitted = {
        key: data.encode()
        for key, data in json.loads((tmp_path / "originals.json").read_text()).items()
    }
    first = next(iter(submitted))
    pending, dest, attempts = _inspect(tmp_path, config, "after-interruption")
    if mode == "before-journal":
        assert stage["receipts"] == ["pending"]
        assert pending == previous and dest == {} and not attempts
        expected = previous
    elif mode == "after-journal":
        assert stage["receipts"] == ["durable"]
        assert pending == submitted and dest == {} and not attempts
        expected = submitted
    elif mode == "partial":
        third = list(submitted)[2]
        assert stage["retiring"] == first
        assert pending == {key: wire_bytes for key, wire_bytes in submitted.items() if key != first}
        assert dest == {key: submitted[key] for key in (first, third)}
        assert [row[2] for row in attempts] == [
            "confirmed_new",
            "transient_failure",
            "uncertain_new",
        ]
        expected = submitted
    else:
        assert dest == {first: submitted[first]}
        assert len(attempts) == 1
        assert pending == ({} if mode == "after-retirement" else submitted)
        if "retirement" in mode:
            assert stage["retiring"] == first
        expected = submitted

    _run(tmp_path, config, HEALTHY, retire=len(pending))
    recovered, committed, all_attempts = _inspect(tmp_path, config, "after-restart")
    assert recovered == {} and committed == expected
    additional = all_attempts[len(attempts) :]
    assert set(row[1] for row in additional) == set(pending)
    assert len(additional) == len(pending)
    assert all(row[0] not in {old[0] for old in attempts} for row in additional)
    for _, identity, outcome in additional:
        assert outcome == ("confirmed_existing" if identity in dest else "confirmed_new")


def test_lc4_repeated_process_restart(tmp_path: Path) -> None:
    config, _ = _provision(tmp_path)
    _run(tmp_path, config, "after-journal", submit=1)
    first, uncommitted, calls = _inspect(tmp_path, config, "first")
    assert len(first) == 1 and not uncommitted and not calls
    _run(tmp_path, config, "after-destination")
    before_retire, dest, once = _inspect(tmp_path, config, "second")
    assert before_retire == dest == first and len(once) == 1
    _run(tmp_path, config, "after-retirement")
    after_retire, same_dest, twice = _inspect(tmp_path, config, "third")
    assert not after_retire and same_dest == first
    assert len(twice) == 2 and twice[-1][2] == "confirmed_existing"
    assert twice[-1][0] != twice[0][0]
    _run(tmp_path, config, HEALTHY)
    assert _inspect(tmp_path, config, "fourth") == (after_retire, same_dest, twice)


if __name__ == "__main__":
    run_scenario(lambda: _child(sys.argv[1]))
