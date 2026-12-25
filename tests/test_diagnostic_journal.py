"""L-B acceptance against disposable SQLite files and real L-A prepared records."""

import json
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Event
from typing import Any, cast
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from test_support.logging_scope import run_logging_case, supervise_logging_case
from test_support.scope import run_scenario, scope_directory, set_stage

from telemetryhub.config import ConfigError, DiagnosticJournalConfig, load_config
from telemetryhub.diagnostic_journal import (
    DiagnosticJournal,
    JournalError,
    JournalFailure,
    JournalUsage,
)
from telemetryhub.infrastructure.diagnostic_admission import VolatileAdmission
from telemetryhub.infrastructure.diagnostic_format import decode, encode
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger
from telemetryhub.infrastructure.sqlite_diagnostic_journal import SQLiteDiagnosticJournal
from telemetryhub.operational_logging import (
    PersistenceAcknowledgement,
    PersistenceStatus,
    PreparedDiagnostic,
    Reliability,
    Severity,
    SubmissionOutcome,
)

NOW = datetime(2026, 1, 12, 3, 4, 5, 678, tzinfo=UTC)


def settings(
    path: Path, *, rows: int = 4, payload: int = 12_000, batch: int = 4
) -> DiagnosticJournalConfig:
    return DiagnosticJournalConfig(path, rows, payload, batch)


def handoff(*, level: Reliability = Reliability.IMPORTANT, rich: bool = False):
    queue = VolatileAdmission(capacity=2, important_reserve=1)
    logger = OperationalDiagnosticLogger(
        admission=queue,
        clock=lambda: NOW,
        service_instance="instance",
        execution_node="node",
        software_revision="revision",
    )
    options: dict[str, Any] = {}
    if rich:
        try:
            raise ValueError("opaque-synthetic-exception-text")
        except ValueError as error:
            options.update(
                context={"items": [1, {"x": [False, None, 2.5]}, "café"], "empty": {}},
                correlation_id="correlation",
                exception=error,
                exception_details="Reviewed failure",
            )
    receipt = logger.submit(
        Severity.WARNING,
        reliability=level,
        event="synthetic.journal",
        component="probe",
        message="Safe diagnostic",
        request_confirmation=True,
        **options,
    )
    entry = queue.take()
    assert receipt.outcome is SubmissionOutcome.ACCEPTED and entry is not None
    assert entry.record.record_id == receipt.record_id and entry.acknowledgements is not None
    return receipt, entry


def record(*, level: Reliability = Reliability.IMPORTANT, rich: bool = False) -> PreparedDiagnostic:
    return handoff(level=level, rich=rich)[1].record


@contextmanager
def provisioned(
    config: DiagnosticJournalConfig,
) -> Iterator[tuple[SQLiteDiagnosticJournal, DiagnosticJournalConfig]]:
    with SQLiteDiagnosticJournal.provision(config) as journal:
        yield journal, replace(config, expected_identity=journal.identity)


def confirmed(record_id: UUID) -> PersistenceAcknowledgement:
    return PersistenceAcknowledgement(record_id, PersistenceStatus.PERSISTED)


def test_lb01_injected_protocol_and_failed_owner_release(tmp_path: Path) -> None:
    run_logging_case(tmp_path, "test_diagnostic_journal", "ownership")


def _owned_writer() -> None:
    scope = scope_directory()
    assert scope is not None
    config = settings(scope / "journal.sqlite")
    original = record()
    with provisioned(config) as (journal, expected):
        port: DiagnosticJournal = journal
        assert port.retain(original).record_id == original.record_id
        with pytest.raises(JournalError) as error:
            SQLiteDiagnosticJournal.reopen(expected)
        assert error.value.failure is JournalFailure.UNAVAILABLE
    with pytest.raises(JournalError) as error:
        SQLiteDiagnosticJournal.reopen(replace(expected, expected_identity=uuid4()))
    assert error.value.failure is JournalFailure.IDENTITY
    with SQLiteDiagnosticJournal.reopen(expected) as restarted:
        assert restarted.inspect(original.record_id) is not None
    with pytest.raises(JournalError) as error:
        restarted.usage()
    assert error.value.failure is JournalFailure.UNAVAILABLE

    class Substitute:
        def usage(self) -> JournalUsage:
            return JournalUsage(0, 0)

    def inspect_usage(dependency: DiagnosticJournal) -> JournalUsage:
        return dependency.usage()

    assert inspect_usage(cast(DiagnosticJournal, Substitute())) == JournalUsage(0, 0)


def test_lb01_imports_have_no_ambient_resources_or_postgres() -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import builtins, importlib.abc, io, os, pathlib, socket, sqlite3, sys
def forbidden(*a, **kw):
    raise AssertionError("unapproved resource access")
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.startswith(("psycopg", "telemetryhub.infrastructure.postgres")):
            forbidden()
sys.meta_path.insert(0, Guard())
builtins.open = io.open = os.open = pathlib.Path.open = socket.socket = sqlite3.connect = forbidden
from telemetryhub.infrastructure.operational_logging import OperationalDiagnosticLogger
assert "telemetryhub.infrastructure.sqlite_diagnostic_journal" not in sys.modules
import telemetryhub.infrastructure.sqlite_diagnostic_journal
""",
        ],
        check=True,
        timeout=10,
    )


def test_lb02_explicit_config_and_no_fallback_open(tmp_path: Path) -> None:
    path = tmp_path / "journal.sqlite"
    yaml = tmp_path / "app.yml"
    yaml.write_text(f"""postgres:
  host: synthetic
  database: synthetic
diagnostic_journal:
  path: {path}
  max_records: 4
  max_payload_bytes: 12000
  max_batch_records: 4
""")
    config = load_config(yaml, environ={}).diagnostic_journal
    assert config == settings(path)
    with pytest.raises(ConfigError):
        yaml.write_text(yaml.read_text().replace("max_records: 4", "max_records: true"))
        load_config(yaml, environ={})
    config = settings(path)
    with pytest.raises(JournalError) as error:
        SQLiteDiagnosticJournal.reopen(replace(config, expected_identity=uuid4()))
    assert error.value.failure is JournalFailure.MISSING and not path.exists()
    with closing(sqlite3.connect(path)) as foreign:
        foreign.execute("CREATE TABLE unrelated(value)")
        foreign.commit()
    before = path.read_bytes()
    with pytest.raises(JournalError) as error:
        SQLiteDiagnosticJournal.reopen(replace(config, expected_identity=uuid4()))
    assert error.value.failure is JournalFailure.INCOMPATIBLE and path.read_bytes() == before
    config = settings(tmp_path / "intended.sqlite")
    with provisioned(config) as (journal, expected):
        assert journal._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert journal._db.execute("PRAGMA synchronous").fetchone() == (2,)
        with pytest.raises(JournalError) as error:
            SQLiteDiagnosticJournal.provision(config)
        assert error.value.failure is JournalFailure.EXISTS
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.identity == expected.expected_identity
        assert journal._db.execute("PRAGMA synchronous").fetchone() == (2,)


def test_lb03_lb04_canonical_roundtrip_integrity_and_optional_fields(tmp_path: Path) -> None:
    rich, sparse = record(rich=True), record()
    config = settings(tmp_path / "journal.sqlite")
    with provisioned(config) as (journal, expected):
        journal.retain_batch([rich, sparse])
        raw = journal._db.execute(
            "SELECT payload, digest, version FROM pending ORDER BY sequence"
        ).fetchall()
    for original, (payload, digest, version) in zip((rich, sparse), raw, strict=True):
        expected_payload = json.dumps(
            json.loads(payload),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        assert version == 1 and payload == expected_payload == encode(original)
        assert sha256(payload).digest() == digest
        assert json.loads(payload)["record_id"] == str(original.record_id)
        assert decode(payload) == original
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        first, second = journal.pending(limit=2)
        assert first.record == rich and second.record == sparse
        assert first.record.timestamp == NOW.isoformat()
        assert (
            first.record.exception is not None
            and first.record.exception.details == "Reviewed failure"
        )
        assert (
            second.record.context is second.record.correlation_id is second.record.exception is None
        )
        with pytest.raises(TypeError):
            cast(Any, first.record.context)["items"][1]["x"] = ()
        assert journal.inspect(rich.record_id) == first


def test_lb05_lb06_atomicity_duplicates_and_conflicts(tmp_path: Path) -> None:
    initial, second, third = record(), record(), record()
    conf = settings(tmp_path / "journal.sqlite", rows=3)
    with provisioned(conf) as (journal, expected):
        one = journal.retain(initial)
        assert one.journal_committed and one.status is PersistenceStatus.DURABLE
        assert journal.retain(initial) == one
        assert journal.usage() == JournalUsage(1, len(encode(initial)))
        conflict = replace(initial, message="Conflicting safe content")
        with pytest.raises(JournalError) as error:
            journal.retain_batch([second, conflict])
        assert (
            error.value.failure is JournalFailure.CONFLICT
            and error.value.record_id == initial.record_id
        )
        assert journal.inspect(second.record_id) is None
        assert journal.usage().pending == 1
        acks = journal.retain_batch([initial, second, second, third])
        assert [ack.record_id for ack in acks] == [
            x.record_id for x in (initial, second, second, third)
        ]
        assert all(ack.journal_committed for ack in acks)
        attempted = record()
        with pytest.raises(JournalError) as error:
            journal.retain_batch([initial, attempted])
        assert error.value.failure is JournalFailure.CAPACITY
        assert error.value.capacity_limits == ("record_count",)
        assert journal.inspect(attempted.record_id) is None
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.retain(initial).journal_committed
        assert journal.usage() == JournalUsage(
            3, sum(len(encode(x)) for x in (initial, second, third))
        )
        assert [entry.record for entry in journal.pending(limit=3)] == [initial, second, third]


def test_lb07_lb16_acknowledgement_follows_real_commit(tmp_path: Path) -> None:
    conf = settings(tmp_path / "journal.sqlite", rows=1)
    receipt, entry = handoff(rich=True)
    publisher = entry.acknowledgements
    assert publisher is not None and receipt.confirm(timeout=0).status is PersistenceStatus.PENDING
    with provisioned(conf) as (journal, expected):
        native_commit = journal._commit

        def before_commit() -> None:
            assert not receipt.confirm(timeout=0).journal_committed
            with closing(sqlite3.connect(conf.path)) as reader:
                assert reader.execute("SELECT count(*) FROM pending").fetchone() == (0,)
            native_commit()

        with patch.object(journal, "_commit", side_effect=before_commit) as check:
            acknowledgement = journal.retain(entry.record)
            check.assert_called_once()
        assert not publisher.publish(PersistenceAcknowledgement(uuid4(), PersistenceStatus.DURABLE))
        assert publisher.publish(acknowledgement)
        confirmed_receipt = receipt.confirm(timeout=0)
        assert confirmed_receipt.journal_committed and not confirmed_receipt.journal_retired
        assert publisher.publish(
            PersistenceAcknowledgement(entry.record.record_id, PersistenceStatus.UNCERTAIN)
        )
        later = receipt.confirm(timeout=0)
        assert later.status is PersistenceStatus.UNCERTAIN and later.journal_committed
        other_receipt, other = handoff()
        with pytest.raises(JournalError) as error:
            journal.retain(other.record)
        assert error.value.failure is JournalFailure.CAPACITY
        assert other_receipt.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert not other_receipt.confirm(timeout=0).journal_committed
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        stored = journal.inspect(entry.record.record_id)
        assert stored is not None and stored.record == entry.record


def test_lb10_post_commit_failure_is_reconciled_after_reopen(tmp_path: Path) -> None:
    config = settings(tmp_path / "journal.sqlite")
    original = record(rich=True)
    with provisioned(config) as (journal, expected):
        native_commit = journal._commit

        def lose_ack() -> None:
            native_commit()
            raise sqlite3.OperationalError("opaque synthetic lost acknowledgement")

        with patch.object(journal, "_commit", side_effect=lose_ack):
            with pytest.raises(JournalError) as error:
                journal.retain(original)
        assert error.value.failure is JournalFailure.UNCERTAIN
        with pytest.raises(JournalError) as unavailable:
            journal.reconcile(original)
        assert unavailable.value.failure is JournalFailure.UNCERTAIN
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.reconcile(record()) is None
        evidence = journal.reconcile(original)
        assert evidence is not None and evidence.journal_committed
        assert journal.retain(original) == evidence and journal.usage().pending == 1
        with pytest.raises(JournalError) as conflict:
            journal.reconcile(replace(original, message="different safe message"))
        assert conflict.value.failure is JournalFailure.CONFLICT
        item = journal.inspect(original.record_id)
        assert item is not None and item.record == original


@pytest.mark.parametrize("stage", ["committed", "uncommitted"])
def test_lb08_lb09_supervised_process_interruption(tmp_path: Path, stage: str) -> None:
    conf = settings(tmp_path / "journal.sqlite")
    previous = record(rich=True)
    with provisioned(conf) as (journal, expected):
        journal.retain(previous)
    first, second = record(rich=True), record()
    assert expected.expected_identity is not None
    (tmp_path / "plan.json").write_text(
        json.dumps(
            {
                "path": str(conf.path),
                "identity": str(expected.expected_identity),
                "records": [encode(obj).decode() for obj in (first, second)],
            }
        )
    )
    result = supervise_logging_case(tmp_path, "test_diagnostic_journal", stage, deadline=2.0)
    assert result.outcome == "timeout" and result.cleanup_ok, result
    assert result.stage["stage"] == stage
    assert result.stage["details"]["records"] == [str(first.record_id), str(second.record_id)]
    cleanup = json.loads((Path(result.artifacts) / "cleanup.json").read_text())
    assert cleanup["verified_live_members"] == []
    with SQLiteDiagnosticJournal.reopen(expected) as recovered:
        expected_records = [previous, first, second] if stage == "committed" else [previous]
        assert [item.record for item in recovered.pending(limit=4)] == expected_records
        if stage == "uncommitted":
            assert recovered.retain_batch([first, second])[0].journal_committed


def _interruption(stage: str) -> None:
    from threading import Event

    path = scope_directory()
    assert path is not None
    plan = json.loads((path.parent / "plan.json").read_text())
    config = replace(settings(Path(plan["path"])), expected_identity=UUID(plan["identity"]))
    records = [decode(data.encode()) for data in plan["records"]]

    def block() -> None:
        set_stage(stage, records=[str(obj.record_id) for obj in records])
        Event().wait()

    with SQLiteDiagnosticJournal.reopen(config) as journal:
        if stage == "uncommitted":
            with patch.object(journal, "_commit", side_effect=block):
                journal.retain_batch(records)
        else:
            evidence = journal.retain_batch(records)
            assert all(ack.journal_committed for ack in evidence)
            block()


def test_lb11_lb12_nondestructive_paging_and_verified_retirement(tmp_path: Path) -> None:
    conf = settings(tmp_path / "journal.sqlite", rows=2)
    receipt, first_entry = handoff(rich=True)
    first, second = first_entry.record, record()
    with provisioned(conf) as (journal, expected):
        journal.retain_batch([first, second])
        page = journal.pending(limit=1)
        assert page == journal.pending(limit=1)
        assert page[0].record == first
        assert [entry.record for entry in journal.pending(limit=1, after=page[0].sequence)] == [
            second
        ]
        for limit in (0, True, 5):
            with pytest.raises(JournalError) as error:
                journal.pending(limit=limit)
            assert error.value.failure is JournalFailure.INVALID
        for wrong in (
            confirmed(second.record_id),
            PersistenceAcknowledgement(first.record_id, PersistenceStatus.PENDING),
            PersistenceAcknowledgement(first.record_id, PersistenceStatus.UNCERTAIN),
            PersistenceAcknowledgement(first.record_id, PersistenceStatus.DURABLE),
        ):
            with pytest.raises(JournalError) as error:
                journal.retire(first.record_id, wrong)
            assert error.value.failure is JournalFailure.INVALID
        assert journal.pending(limit=2)[0].record == first
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.pending(limit=1) == page
        evidence = journal.retire(first.record_id, confirmed(first.record_id))
        assert evidence is not None and evidence.journal_committed and evidence.journal_retired
        assert evidence.status is PersistenceStatus.PERSISTED
        assert journal.retire(first.record_id, confirmed(first.record_id)) is None
        unknown = uuid4()
        assert journal.retire(unknown, confirmed(unknown)) is None
        publisher = first_entry.acknowledgements
        assert publisher is not None and publisher.publish(evidence)
        assert publisher.publish(
            PersistenceAcknowledgement(first.record_id, PersistenceStatus.UNCERTAIN)
        )
        observed = receipt.confirm(timeout=0)
        assert observed.status is PersistenceStatus.UNCERTAIN
        assert observed.journal_committed and observed.journal_retired
        assert not publisher.publish(
            PersistenceAcknowledgement(first.record_id, PersistenceStatus.LOST)
        )
        assert receipt.confirm(timeout=0) == observed
        with pytest.raises(ValueError):
            PersistenceAcknowledgement(
                first.record_id, PersistenceStatus.PENDING, journal_committed=True
            )
        with pytest.raises(ValueError):
            PersistenceAcknowledgement(
                first.record_id, PersistenceStatus.PERSISTED, journal_retired=True
            )
        assert journal.usage() == JournalUsage(1, len(encode(second)))
        added = record()
        assert journal.retain(added).journal_committed
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.inspect(first.record_id) is None
        assert [x.record for x in journal.pending(limit=2)] == [second, added]


def test_lb13_byte_capacity_and_actual_sqlite_page_refusal(tmp_path: Path) -> None:
    initial, other = record(), record(rich=True)
    conf = settings(tmp_path / "journal.sqlite", payload=len(encode(initial)))
    with provisioned(conf) as (journal, expected):
        journal.retain(initial)
        assert journal.retain(initial).journal_committed
        with pytest.raises(JournalError) as error:
            journal.retain(other)
        assert error.value.failure is JournalFailure.CAPACITY
        assert error.value.capacity_limits == ("payload_bytes",)
        assert journal.usage() == JournalUsage(1, len(encode(initial)))
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.usage() == JournalUsage(1, len(encode(initial)))
    conf = settings(tmp_path / "sqlite-limit.sqlite", payload=120_000)
    with provisioned(conf) as (journal, expected):
        journal.retain(initial)
        pages = journal._db.execute("PRAGMA page_count").fetchone()[0]
        journal._db.execute(f"PRAGMA max_page_count={pages}")
        with pytest.raises(JournalError) as error:
            journal.retain(replace(other, message="x" * 70_000))
        assert error.value.failure is JournalFailure.STORAGE_FULL
        assert error.value.capacity_limits == ()
        assert journal.usage() == JournalUsage(1, len(encode(initial)))
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.pending(limit=4)[0].record == initial


@pytest.mark.parametrize("alteration", ["payload", "digest", "version", "identity", "malformed"])
def test_lb14_corruption_refuses_record_and_preserves_unaffected(
    tmp_path: Path, alteration: str
) -> None:
    first, second = record(), record(rich=True)
    conf = settings(tmp_path / "journal.sqlite")
    with provisioned(conf) as (journal, expected):
        journal.retain_batch([first, second])
    with closing(sqlite3.connect(conf.path)) as db, db:
        if alteration == "version":
            db.execute("UPDATE pending SET version=2 WHERE record_id=?", (str(first.record_id),))
        elif alteration == "digest":
            db.execute(
                "UPDATE pending SET digest=? WHERE record_id=?", (b"0" * 32, str(first.record_id))
            )
        else:
            payload = encode(first)
            if alteration == "identity":
                payload = payload.replace(str(first.record_id).encode(), str(uuid4()).encode())
            elif alteration == "malformed":
                payload = b"!" + payload[1:]
            else:
                payload = payload.replace(b"Safe diagnostic", b"Fake diagnostic")
            if alteration != "payload":
                db.execute(
                    "UPDATE pending SET digest=? WHERE record_id=?",
                    (sha256(payload).digest(), str(first.record_id)),
                )
            db.execute(
                "UPDATE pending SET payload=? WHERE record_id=?", (payload, str(first.record_id))
            )
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        for access in (
            lambda: journal.inspect(first.record_id),
            lambda: journal.pending(limit=2),
            lambda: journal.retire(first.record_id, confirmed(first.record_id)),
        ):
            with pytest.raises(JournalError) as error:
                access()
            assert error.value.failure is JournalFailure.RECORD_INTEGRITY
            assert error.value.record_id == first.record_id
        item = journal.inspect(second.record_id)
        assert item is not None and item.record == second
        assert journal.usage().pending == 2


def test_lb14_lb15_structural_damage_and_rollback_preserve_resource(tmp_path: Path) -> None:
    conf = settings(tmp_path / "damaged.sqlite")
    payload = b"synthetic non-sqlite resource"
    conf.path.write_bytes(payload)
    with pytest.raises(JournalError) as error:
        SQLiteDiagnosticJournal.reopen(replace(conf, expected_identity=uuid4()))
    assert error.value.failure is JournalFailure.STRUCTURAL and conf.path.read_bytes() == payload
    conf = settings(tmp_path / "rollback.sqlite")
    first, second = record(), record()
    with provisioned(conf) as (journal, expected):
        journal.retain(first)
        with pytest.raises(JournalError) as error:
            journal.retain_batch([second, record(level=Reliability.ROUTINE)])
        assert error.value.failure is JournalFailure.INELIGIBLE
        assert journal.inspect(second.record_id) is None
        assert journal.usage() == JournalUsage(1, len(encode(first)))
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.pending(limit=2)[0].record == first


def test_lb06_rolls_back_real_insert_when_transaction_body_fails(tmp_path: Path) -> None:
    config = settings(tmp_path / "journal.sqlite")
    first, second = record(), record()
    with provisioned(config) as (journal, expected):
        journal.retain(first)
        original = journal._add
        with patch.object(journal, "_add", wraps=original) as add:

            def fail_after_insert(*args: Any) -> Any:
                original(*args)
                raise sqlite3.OperationalError("synthetic write failure with unsafe payload text")

            add.side_effect = fail_after_insert
            with pytest.raises(JournalError) as error:
                journal.retain(second)
            assert error.value.failure is JournalFailure.UNAVAILABLE
            assert "unsafe payload" not in str(error.value)
        assert journal.usage().pending == 1
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.inspect(second.record_id) is None


def test_lb06_lb13_rejects_batch_after_inserting_first_new_row(tmp_path: Path) -> None:
    first, second, third = record(), record(), record()
    for kind in ("count", "bytes"):
        config = settings(
            tmp_path / f"{kind}.sqlite",
            rows=2 if kind == "count" else 4,
            payload=12_000 if kind == "count" else len(encode(first)) + len(encode(second)),
        )
        with provisioned(config) as (journal, expected):
            journal.retain(first)
            with pytest.raises(JournalError) as error:
                journal.retain_batch([second, third])
            assert error.value.failure is JournalFailure.CAPACITY
            assert error.value.record_id == third.record_id
            assert journal.inspect(second.record_id) is None
        with SQLiteDiagnosticJournal.reopen(expected) as journal:
            assert journal.usage() == JournalUsage(1, len(encode(first)))
            assert [item.record for item in journal.pending(limit=2)] == [first]


def test_lb02_unavailable_wal_fails_without_downgrade_and_releases_resources(
    tmp_path: Path,
) -> None:
    config = settings(tmp_path / "no-wal.sqlite")
    connection = sqlite3.connect(":memory:", autocommit=True)
    assert connection.execute("PRAGMA journal_mode").fetchone() == ("memory",)
    with patch("sqlite3.connect", return_value=connection):
        with pytest.raises(JournalError) as error:
            SQLiteDiagnosticJournal.provision(config)
        assert error.value.failure is JournalFailure.INCOMPATIBLE
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")
    with pytest.raises(JournalError) as error:
        SQLiteDiagnosticJournal.reopen(replace(config, expected_identity=uuid4()))
    assert error.value.failure is JournalFailure.INCOMPATIBLE


def test_lb06_lb07_commit_refusal_keeps_receipt_pending(tmp_path: Path) -> None:
    first = record()
    receipt, entry = handoff()
    config = settings(tmp_path / "commit-refused.sqlite")
    with provisioned(config) as (journal, expected):
        journal.retain(first)
        with patch.object(
            journal, "_commit", side_effect=sqlite3.OperationalError("synthetic precommit refusal")
        ):
            with pytest.raises(JournalError) as error:
                journal.retain(entry.record)
        assert error.value.failure is JournalFailure.UNCERTAIN
        assert receipt.confirm(timeout=0).status is PersistenceStatus.PENDING
        assert not receipt.confirm(timeout=0).journal_committed
    with SQLiteDiagnosticJournal.reopen(expected) as journal:
        assert journal.reconcile(entry.record) is None
        assert journal.usage() == JournalUsage(1, len(encode(first)))


def test_lb15_producer_progress_while_journal_writer_is_stalled(tmp_path: Path) -> None:
    run_logging_case(tmp_path, "test_diagnostic_journal", "producer-isolation")


def _producer_isolation() -> None:
    scope = scope_directory()
    assert scope is not None
    config = settings(scope / "isolated.sqlite")
    entered, release = Event(), Event()
    original = record()
    pool = VolatileAdmission(capacity=1, important_reserve=1)
    logger = OperationalDiagnosticLogger(admission=pool)

    def persist() -> None:
        with SQLiteDiagnosticJournal.provision(config) as journal:
            commit = journal._commit

            def block_then_commit() -> None:
                entered.set()
                assert release.wait(4)
                commit()

            with patch.object(journal, "_commit", side_effect=block_then_commit):
                assert journal.retain(original).journal_committed

    with ThreadPoolExecutor(max_workers=1) as executor:
        done = executor.submit(persist)
        try:
            assert entered.wait(2) and not done.done()
            for outcome in (SubmissionOutcome.ACCEPTED, SubmissionOutcome.REJECTED):
                receipt = logger.submit(
                    Severity.INFO,
                    reliability=Reliability.IMPORTANT,
                    event="synthetic.parallel",
                    component="probe",
                    message="Safe diagnostic",
                    request_confirmation=True,
                )
                assert receipt.outcome is outcome
                assert not receipt.confirm(timeout=0).journal_committed
            assert pool.snapshot().pending == 1 and not done.done()
        finally:
            release.set()
        done.result(timeout=2)


@pytest.mark.parametrize("limit", ["record-count", "payload-bytes", "both"])
def test_lb13_reduced_capacity_allows_draining_and_resumes_admission(
    tmp_path: Path, limit: str
) -> None:
    run_logging_case(tmp_path, "test_diagnostic_journal", f"reduce-{limit}")


def _reduced_capacity(limit: str) -> None:
    scope = scope_directory()
    assert scope is not None
    first = record(rich=True)
    second, third, survivor, candidate, excess = [
        replace(first, record_id=uuid4()) for _ in range(5)
    ]
    records = [first, second, third, survivor]
    size = len(encode(first))
    assert all(len(encode(item)) == size for item in (*records, candidate, excess))
    config = settings(scope / "journal.sqlite", rows=6, payload=6 * size)
    with provisioned(config) as (journal, expected):
        journal.retain_batch(records)
        originals = journal.pending(limit=4)
        assert [entry.record for entry in originals] == records
        assert journal.usage() == JournalUsage(4, 4 * size)

    reduced = replace(
        expected,
        max_records=2 if limit in ("record-count", "both") else config.max_records,
        max_payload_bytes=2 * size
        if limit in ("payload-bytes", "both")
        else config.max_payload_bytes,
    )
    assert (4 > reduced.max_records, 4 * size > reduced.max_payload_bytes) == (
        limit != "payload-bytes",
        limit != "record-count",
    )
    set_stage("reopen-above-configured-capacity", limit=limit)
    with SQLiteDiagnosticJournal.reopen(reduced) as journal:
        assert journal.identity == expected.expected_identity
        assert journal._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert journal._db.execute("PRAGMA synchronous").fetchone() == (2,)
        page = journal.pending(limit=2)
        assert page + journal.pending(limit=2, after=page[-1].sequence) == originals
        for entry in originals:
            assert journal.inspect(entry.record.record_id) == entry
            evidence = journal.reconcile(entry.record)
            assert evidence is not None and evidence.status is PersistenceStatus.DURABLE
            assert evidence.record_id == entry.record.record_id and evidence.journal_committed
        assert journal.retain(first) == journal.reconcile(first)
        duplicates = journal.retain_batch([second, survivor, second])
        assert [ack.record_id for ack in duplicates] == [
            second.record_id,
            survivor.record_id,
            second.record_id,
        ]
        assert all(ack.journal_committed for ack in duplicates)
        assert journal.usage() == JournalUsage(4, 4 * size)
        with pytest.raises(JournalError) as denied:
            journal.retire(first.record_id, confirmed(second.record_id))
        assert denied.value.failure is JournalFailure.INVALID
        with pytest.raises(JournalError) as denied:
            journal.retain_batch([first, candidate])
        assert denied.value.failure is JournalFailure.CAPACITY
        assert denied.value.record_id == candidate.record_id
        assert journal.pending(limit=4) == originals

        set_stage("partial-drain-and-limit-boundary", limit=limit)
        for count, observation in ((4, first), (3, second), (2, third)):
            with pytest.raises(JournalError) as denied:
                journal.retain(candidate)
            assert denied.value.failure is JournalFailure.CAPACITY
            assert journal.reconcile(candidate) is None
            assert journal.usage() == JournalUsage(count, count * size)
            retirement = journal.retire(observation.record_id, confirmed(observation.record_id))
            assert retirement is not None and retirement.journal_retired
            assert retirement.record_id == observation.record_id

    set_stage("admission-resumes-with-configured-limits", limit=limit)
    with SQLiteDiagnosticJournal.reopen(reduced) as journal:
        assert journal.pending(limit=4) == originals[-1:]
        assert journal.usage() == JournalUsage(1, size)
        with pytest.raises(JournalError) as denied:
            journal.retain_batch([survivor, candidate, excess])
        assert denied.value.failure is JournalFailure.CAPACITY
        assert denied.value.record_id == excess.record_id
        assert journal.inspect(candidate.record_id) is None
        assert journal.inspect(excess.record_id) is None
        assert journal.usage() == JournalUsage(1, size)
        if limit in ("payload-bytes", "both"):
            with pytest.raises(JournalError) as denied:
                journal.retain(replace(candidate, message=candidate.message + "x"))
            assert denied.value.failure is JournalFailure.CAPACITY
            assert journal.usage() == JournalUsage(1, size)
        retained = journal.retain_batch([survivor, candidate])
        assert [ack.record_id for ack in retained] == [survivor.record_id, candidate.record_id]
        assert all(ack.journal_committed for ack in retained)
        assert journal.usage() == JournalUsage(2, 2 * size)

    with SQLiteDiagnosticJournal.reopen(reduced) as journal:
        entries = journal.pending(limit=4)
        assert entries[0] == originals[-1]
        assert [entry.record for entry in entries] == [survivor, candidate]
        assert journal.usage() == JournalUsage(2, 2 * size)
        for retired in records[:-1]:
            assert journal.inspect(retired.record_id) is None
        with pytest.raises(JournalError) as denied:
            journal.retain(excess)
        assert denied.value.failure is JournalFailure.CAPACITY
    print(
        f"{limit}: recovered four records, retired three and reopened with two intact", flush=True
    )


def test_lb13_reduced_capacity_preserves_reopen_validation(tmp_path: Path) -> None:
    run_logging_case(tmp_path, "test_diagnostic_journal", "reduce-invalid-resource")


def _reduced_capacity_invalid_resource() -> None:
    scope = scope_directory()
    assert scope is not None
    config = settings(scope / "journal.sqlite")
    with provisioned(config) as (journal, expected):
        journal.retain_batch([record(), record(rich=True)])
    reduced = replace(expected, max_records=1, max_payload_bytes=1)

    set_stage("validate-identity-under-reduced-limits")
    with pytest.raises(JournalError) as error:
        SQLiteDiagnosticJournal.reopen(replace(reduced, expected_identity=uuid4()))
    assert error.value.failure is JournalFailure.IDENTITY

    set_stage("validate-format-under-reduced-limits")
    with closing(sqlite3.connect(config.path)) as db, db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(JournalError) as error:
        SQLiteDiagnosticJournal.reopen(reduced)
    assert error.value.failure is JournalFailure.INCOMPATIBLE

    set_stage("validate-accounting-under-reduced-limits")
    with closing(sqlite3.connect(config.path)) as db, db:
        db.execute("PRAGMA user_version=1")
        db.execute("UPDATE journal_meta SET payload_bytes=payload_bytes+1")
    with pytest.raises(JournalError) as error:
        SQLiteDiagnosticJournal.reopen(reduced)
    assert error.value.failure is JournalFailure.STRUCTURAL

    set_stage("reject-damaged-resource-under-reduced-limits")
    damaged = scope / "damaged.sqlite"
    corrupt = b"synthetic damage"
    damaged.write_bytes(corrupt)
    with pytest.raises(JournalError) as error:
        SQLiteDiagnosticJournal.reopen(replace(reduced, path=damaged))
    assert error.value.failure is JournalFailure.STRUCTURAL
    assert damaged.read_bytes() == corrupt


if __name__ == "__main__":
    name = sys.argv[1]
    scenarios = {
        "ownership": _owned_writer,
        "producer-isolation": _producer_isolation,
        "reduce-invalid-resource": _reduced_capacity_invalid_resource,
    }
    if name in scenarios:
        run_scenario(scenarios[name])
    elif name.startswith("reduce-"):
        run_scenario(lambda: _reduced_capacity(name.removeprefix("reduce-")))
    else:
        run_scenario(lambda: _interruption(name))
