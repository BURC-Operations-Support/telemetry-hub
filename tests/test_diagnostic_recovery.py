"""L-C4.0 recovery probes using the actual SQLite connection on its owner."""

import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from test_diagnostic_delivery import submit
from test_diagnostic_scheduling import Scheduled, until
from test_diagnostic_workers import WAIT, JournalProbe
from test_support.logging_scope import run_logging_case
from test_support.scope import run_scenario, set_stage

from telemetryhub.diagnostic_journal import JournalError, JournalFailure
from telemetryhub.infrastructure.diagnostic_delivery import Metric
from telemetryhub.infrastructure.diagnostic_format import encode
from telemetryhub.infrastructure.sqlite_diagnostic_journal import SQLiteDiagnosticJournal
from telemetryhub.operational_logging import (
    PersistenceStatus,
    Reliability,
    Severity,
    SubmissionOutcome,
)


class Faulted(Scheduled):
    """Test-only seam. SQLite statements and policies run only on the owner."""

    def __init__(self, **limits: Any) -> None:
        super().__init__(**limits)
        self.fault = "none"
        self.clear = Event()
        self.allow_reopen = Event()
        self.allow_reopen.set()
        self.wrong_identity = Event()
        self.open_attempts = 0
        self.authorizer_denials: list[str] = []

    @contextmanager
    def journal_resource(self) -> Iterator[Any]:
        self.open_attempts += 1
        self.trace("journal.open_attempt")
        if not self.allow_reopen.is_set() and self.open_attempts > 1:
            raise JournalError(JournalFailure.UNAVAILABLE)
        config = self.config
        if self.wrong_identity.is_set() and self.open_attempts > 1:
            config = replace(config, expected_identity=uuid4())
        with SQLiteDiagnosticJournal.reopen(config) as journal:
            assert journal.identity == self.config.expected_identity
            self.trace("journal.open")
            probe = FaultProbe(self, journal)
            try:
                yield probe
            finally:
                self.trace("journal.close")


class FaultProbe(JournalProbe):
    def __init__(self, h: Faulted, journal: SQLiteDiagnosticJournal) -> None:
        super().__init__(h, journal)
        self.faulted = h

    def __getattr__(self, name: str) -> Any:
        original = super().__getattr__(name)

        def call(*args: Any, **kwargs: Any) -> Any:
            fault = self.faulted.fault
            db = self.journal._db
            if self.faulted.clear.is_set():
                db.set_authorizer(None)
                db.execute("DROP TRIGGER IF EXISTS temp.refuse_retirement")
                db.execute("PRAGMA max_page_count=1000")
            elif fault == "full" and name == "retain_batch":
                pages = db.execute("PRAGMA page_count").fetchone()[0]
                assert db.execute(f"PRAGMA max_page_count={pages}").fetchone() == (pages,)
            elif fault == "too-big" and name == "retain_batch":
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024)
            elif fault == "retirement-full" and name == "retire":
                pages = db.execute("PRAGMA page_count").fetchone()[0]
                db.execute(f"PRAGMA max_page_count={pages}")
                db.execute(
                    "CREATE TEMP TRIGGER IF NOT EXISTS refuse_retirement AFTER DELETE ON pending "
                    "BEGIN UPDATE journal_meta SET identity=hex(zeroblob(50000)); END"
                )
            elif fault in ("rollback", "ordinary", "retirement-rollback") and (
                (fault == "retirement-rollback" and name == "retire")
                or (fault != "retirement-rollback" and name == "retain_batch")
            ):
                target = (
                    sqlite3.SQLITE_DELETE
                    if fault == "retirement-rollback"
                    else sqlite3.SQLITE_INSERT
                )

                def authorizer(
                    action: int,
                    a: str | None,
                    b: str | None,
                    database: str | None,
                    trigger: str | None,
                ) -> int:
                    if action == target and a == "pending":
                        self.faulted.authorizer_denials.append("write")
                        return sqlite3.SQLITE_DENY
                    if (
                        fault != "ordinary"
                        and action == sqlite3.SQLITE_TRANSACTION
                        and a == "ROLLBACK"
                    ):
                        self.faulted.authorizer_denials.append("rollback")
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK

                db.set_authorizer(authorizer)
            return original(*args, **kwargs)

        return call


def _big(h: Scheduled):
    receipt = h.logger.submit(
        Severity.INFO,
        reliability=Reliability.IMPORTANT,
        event="synthetic.large",
        component="test",
        message="x" * 70_000,
        correlation_id="retention-4",
        context={"synthetic": [1, {"safe": True}]},
        request_confirmation=True,
    )
    assert receipt.outcome is SubmissionOutcome.ACCEPTED
    entry = h.admission.take()
    assert entry is not None and entry.record.record_id == receipt.record_id
    assert 65_000 < len(encode(entry.record)) < h.config.max_payload_bytes
    assert h.admission.admit(entry).value == "accepted"
    return receipt, entry.record


def _physical():
    h = Faulted()
    h.fault = "full"
    receipt, original = _big(h)
    try:
        assert h.workers.start()
        until(lambda: h.counts(Metric.JOURNAL_FAILURE) == 1)
        until(
            lambda: (
                h.scheduled_state().journal_retry_at == 110 or h.scheduled_state().journal_degraded
            )
        )
        assert h.scheduled_state().journal_degraded is None
        assert not h.scheduled_state().capacity_waiting
        assert h.workers.state().coordinator.staged == (receipt.record_id,)
        assert receipt.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert not h.destination.committed
        h.advance(110)
        until(lambda: h.scheduled_state().journal_retry_at == 130)
        assert h.counts(Metric.JOURNAL_FAILURE) == 2
        h.clear.set()
        h.advance(130)
        assert receipt.confirm(timeout=WAIT).journal_committed
        until(lambda: h.counts(Metric.RETIRED) == 1)
    finally:
        h.close()
    assert h.open_attempts == 1
    assert list(h.destination.committed.values()) == [original]


def _rollback():
    h = Faulted()
    h.fault = "rollback"
    receipt, original = _big(h)
    try:
        assert h.workers.start()
        until(lambda: h.scheduled_state().journal_retry_at == 110)
        assert h.authorizer_denials == ["write", "rollback"]
        failure = h.workers.state().coordinator.staging_failure
        assert failure is not None and failure.category == JournalFailure.UNCERTAIN
        assert h.workers.state().coordinator.staged == (receipt.record_id,)
        assert not receipt.confirm(timeout=0).journal_committed
        assert h.open_attempts == 1
        h.clear.set()
        h.allow_reopen.clear()
        h.advance(110)
        until(lambda: h.scheduled_state().journal_retry_at == 130)
        assert h.open_attempts == 2 and h.deliveries() == 0
        h.allow_reopen.set()
        h.advance(130)
        assert receipt.confirm(timeout=WAIT).journal_committed
        until(lambda: h.counts(Metric.RETIRED) == 1)
    finally:
        h.close()
    labels = [label for label, _ in h.entries()]
    assert h.open_attempts == 3
    assert len({tid for label, tid in h.entries() if label.startswith("journal.")}) == 1
    reopened = max(index for index, label in enumerate(labels) if label == "journal.open")
    assert labels[reopened:].index("journal.reconcile") < labels[reopened:].index(
        "journal.retain_batch"
    )
    assert list(h.destination.committed.values()) == [original]


def _other_boundaries():
    for fault in ("ordinary", "too-big", "identity"):
        h = Faulted()
        h.fault = "rollback" if fault == "identity" else fault
        receipt, original = _big(h)
        try:
            assert h.workers.start()
            until(lambda: h.counts(Metric.JOURNAL_FAILURE) == 1)
            if fault == "too-big":
                until(lambda: h.scheduled_state().journal_degraded is not None)
                assert h.scheduled_state().journal_degraded == "record_too_large"
                assert h.scheduled_state().journal_retry_at is None
                assert h.deliveries() == 0
                continue
            until(lambda: h.scheduled_state().journal_retry_at == 110)
            h.clear.set()
            if fault == "identity":
                h.wrong_identity.set()
            h.advance(110)
            if fault == "identity":
                until(lambda: h.scheduled_state().journal_degraded == JournalFailure.IDENTITY)
                assert h.open_attempts == 2
                assert h.workers.state().coordinator.staged == (receipt.record_id,)
                assert not receipt.confirm(timeout=0).journal_committed
                assert h.deliveries() == 0
            else:
                assert receipt.confirm(timeout=WAIT).journal_committed
                until(lambda: h.counts(Metric.RETIRED) == 1)
                assert h.open_attempts == 1 and list(h.destination.committed.values()) == [original]
        finally:
            h.close()


def _retirement():
    for fault in ("retirement-full", "retirement-rollback"):
        h = Faulted(staging=1)
        h.fault = fault
        first = submit(h.logger)
        try:
            assert h.workers.start()
            until(
                lambda: (
                    h.scheduled_state().journal_retry_at == 110
                    or h.scheduled_state().journal_degraded
                )
            )
            assert h.scheduled_state().journal_degraded is None
            view = h.workers.state().coordinator
            assert view.retirement_pending == (first.record_id,)
            assert (
                view.counts[Metric.DOWNSTREAM_CONFIRMED] == 1 and view.counts[Metric.RETIRED] == 0
            )
            assert view.retirement_failure is not None
            category = "storage_full" if fault == "retirement-full" else JournalFailure.UNCERTAIN
            assert view.retirement_failure.category == category
            second = submit(h.logger, index=2)
            assert h.deliveries() == 1
            h.clear.set()
            h.advance(110)
            assert second.confirm(timeout=WAIT).journal_committed
            until(lambda: h.counts(Metric.RETIRED) == 2)
        finally:
            h.close()
        assert [r.records[0].record_id for r in h.destination.attempts] == [
            first.record_id,
            second.record_id,
        ]
        assert h.open_attempts == (1 if fault == "retirement-full" else 2)
        with SQLiteDiagnosticJournal.reopen(h.config) as journal:
            assert journal.usage().pending == journal.usage().payload_bytes == 0


CASES = {
    "physical": _physical,
    "rollback": _rollback,
    "other-boundaries": _other_boundaries,
    "retirement": _retirement,
}


@pytest.mark.parametrize("case", CASES)
def test_lc40_recovery_amendments(tmp_path: Path, case: str) -> None:
    run_logging_case(tmp_path, "test_diagnostic_recovery", case)


if __name__ == "__main__":
    case = sys.argv[1]

    def scenario() -> None:
        set_stage(case)
        CASES[case]()

    run_scenario(scenario)
