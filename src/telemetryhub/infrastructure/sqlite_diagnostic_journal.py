"""Owned host-local SQLite WAL journal for L-A important observations."""

import os
import sqlite3
import stat
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from fcntl import LOCK_EX, LOCK_NB, flock
from hashlib import sha256
from types import TracebackType
from typing import Any, Self
from uuid import UUID, uuid4

from telemetryhub.config import (
    ConfigError,
    DiagnosticJournalConfig,
    validate_diagnostic_journal_config,
)
from telemetryhub.diagnostic_journal import (
    JournalCapacityLimit,
    JournalEntry,
    JournalError,
    JournalFailure,
    JournalUsage,
)
from telemetryhub.infrastructure.diagnostic_format import FORMAT_VERSION, decode, encode
from telemetryhub.operational_logging import (
    PersistenceAcknowledgement,
    PersistenceStatus,
    PreparedDiagnostic,
    Reliability,
)

_APPLICATION_ID = 0x54484A31  # THJ1
_SCHEMA_VERSION = 1
_SCHEMA = {
    "journal_meta": """CREATE TABLE journal_meta (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        identity TEXT NOT NULL,
        pending_count INTEGER NOT NULL CHECK (pending_count >= 0),
        payload_bytes INTEGER NOT NULL CHECK (payload_bytes >= 0)
    ) STRICT""",
    "pending": """CREATE TABLE pending (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        record_id TEXT NOT NULL UNIQUE,
        version INTEGER NOT NULL,
        payload BLOB NOT NULL,
        digest BLOB NOT NULL CHECK (length(digest) = 32)
    ) STRICT""",
}
_ROW_FIELDS = "sequence, record_id, version, payload, digest"


def _sqlite_failure(exc: sqlite3.Error) -> JournalFailure:
    code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
    if code in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_SCHEMA):
        return JournalFailure.STRUCTURAL
    if code == sqlite3.SQLITE_FULL:
        return JournalFailure.STORAGE_FULL
    if code == sqlite3.SQLITE_TOOBIG:
        return JournalFailure.RECORD_TOO_LARGE
    return JournalFailure.UNAVAILABLE


def _durable(record_id: UUID) -> PersistenceAcknowledgement:
    return PersistenceAcknowledgement(record_id, PersistenceStatus.DURABLE, journal_committed=True)


def _valid_id(record_id: UUID) -> bool:
    return type(record_id) is UUID and record_id.version == 4


def _configure(db: sqlite3.Connection) -> None:
    mode = db.execute("PRAGMA journal_mode=WAL").fetchone()
    db.execute("PRAGMA synchronous=FULL")
    if mode != ("wal",) or db.execute("PRAGMA journal_mode").fetchone() != ("wal",):
        raise JournalError(JournalFailure.INCOMPATIBLE)
    if db.execute("PRAGMA synchronous").fetchone() != (2,):
        raise JournalError(JournalFailure.INCOMPATIBLE)


def _verify(db: sqlite3.Connection, expected: UUID) -> None:
    # Check identity and format before changing settings on a possibly unrelated database.
    if db.execute("PRAGMA application_id").fetchone() != (_APPLICATION_ID,):
        raise JournalError(JournalFailure.INCOMPATIBLE)
    if db.execute("PRAGMA user_version").fetchone() != (_SCHEMA_VERSION,):
        raise JournalError(JournalFailure.INCOMPATIBLE)
    schema = db.execute("SELECT name, sql FROM sqlite_schema WHERE sql IS NOT NULL").fetchall()
    if dict((name, sql) for name, sql in schema if name != "sqlite_sequence") != _SCHEMA:
        raise JournalError(JournalFailure.STRUCTURAL)
    meta = db.execute(
        "SELECT identity, pending_count, payload_bytes FROM journal_meta WHERE singleton=1"
    ).fetchone()
    if meta is None:
        raise JournalError(JournalFailure.STRUCTURAL)
    if meta[0] != str(expected):
        raise JournalError(JournalFailure.IDENTITY)
    if db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",):
        raise JournalError(JournalFailure.STRUCTURAL)
    # Check logical counters once per reopen. Payload validation is per presentation,
    # so a damaged payload does not prevent independent reads of intact records.
    actual = db.execute(
        "SELECT count(*), coalesce(sum(length(payload)), 0) FROM pending"
    ).fetchone()
    if actual != meta[1:]:
        raise JournalError(JournalFailure.STRUCTURAL)


class SQLiteDiagnosticJournal:
    """Single designated writer and caller thread for one owned journal.

    Factories acquire a nonblocking cooperating flock on a stable sibling
    lock file and one host-local SQLite connection. Use as a context manager on the opening
    thread. Calls are synchronous consumer operations, never an L-A producer
    sink. External writers, file replacement, network filesystems and forked
    handle reuse are outside the contract.
    """

    def __init__(
        self, db: sqlite3.Connection, fd: int, config: DiagnosticJournalConfig, identity: UUID
    ):
        self._db = db
        self._fd: int | None = fd
        self._config = config
        self._identity = identity
        self._usable = True

    @property
    def identity(self) -> UUID:
        """Persisted resource UUID. Record it independently for explicit reopening."""
        return self._identity

    @classmethod
    def provision(cls, config: DiagnosticJournalConfig) -> Self:
        """Exclusively create a new resource. An existing file is never reset."""
        return cls._open(config, create=True)

    @classmethod
    def reopen(cls, config: DiagnosticJournalConfig) -> Self:
        """Open the intended resource so retained records can be read and drained.

        Capacity limits apply to additions, including after a limit reduction.
        """
        return cls._open(config, create=False)

    @classmethod
    def _open(cls, config: DiagnosticJournalConfig, *, create: bool) -> Self:
        try:
            validate_diagnostic_journal_config(config)
        except ConfigError:
            raise JournalError(JournalFailure.INVALID) from None
        expected = config.expected_identity
        if create:
            if expected is not None:
                raise JournalError(JournalFailure.INVALID)
            # A missing main file with leftovers is not an unused journal location.
            if any(
                os.path.lexists(f"{config.path}{suffix}")
                for suffix in ("-wal", "-shm", "-journal", ".writer-lock")
            ):
                raise JournalError(JournalFailure.EXISTS)
            expected = uuid4()
        if expected is None:
            raise JournalError(JournalFailure.INVALID)

        fd = None
        db = None
        acquired = False
        try:
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            lock_path = f"{config.path}.writer-lock"
            if create:
                main = os.open(config.path, flags | os.O_CREAT | os.O_EXCL, 0o600)
                os.close(main)
                fd = os.open(lock_path, flags | os.O_CREAT | os.O_EXCL, 0o600)
            else:
                if not stat.S_ISREG(config.path.lstat().st_mode):
                    raise JournalError(JournalFailure.INCOMPATIBLE)
                try:
                    fd = os.open(lock_path, flags)
                except FileNotFoundError:
                    # Diagnose a foreign or damaged main file without creating
                    # ownership metadata or permitting writes to an unowned file.
                    with closing(
                        sqlite3.connect(
                            f"{config.path.as_uri()}?mode=ro",
                            uri=True,
                            timeout=0,
                            autocommit=True,
                        )
                    ) as unowned:
                        _verify(unowned, expected)
                    raise JournalError(JournalFailure.UNAVAILABLE) from None
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise JournalError(JournalFailure.INCOMPATIBLE)
            # On some hosts flock on the database inode conflicts with SQLite's
            # native file locks. Use a separate stable inode and never unlink it.
            flock(fd, LOCK_EX | LOCK_NB)
            db = sqlite3.connect(
                f"{config.path.as_uri()}?mode=rw", uri=True, timeout=0, autocommit=True
            )
            # Avoid a close-time checkpoint before proving this is our resource.
            db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
            if create:
                _configure(db)
                db.execute("BEGIN IMMEDIATE")
                for sql in _SCHEMA.values():
                    db.execute(sql)
                db.execute(f"PRAGMA application_id={_APPLICATION_ID}")
                db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
                db.execute("INSERT INTO journal_meta VALUES (1, ?, 0, 0)", (str(expected),))
                db.execute("COMMIT")
                _verify(db, expected)
            else:
                _verify(db, expected)
                _configure(db)
            db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, False)
            journal = cls(db, fd, config, expected)
            acquired = True
            return journal
        except FileExistsError:
            raise JournalError(JournalFailure.EXISTS) from None
        except FileNotFoundError:
            raise JournalError(JournalFailure.MISSING) from None
        except OSError:
            raise JournalError(JournalFailure.UNAVAILABLE) from None
        except sqlite3.Error as exc:
            raise JournalError(_sqlite_failure(exc)) from None
        finally:
            if not acquired:
                # Close rolls back a failed initialization transaction. Never
                # delete a failed resource automatically, including its sidecars.
                try:
                    if db is not None:
                        db.close()
                finally:
                    if fd is not None:
                        os.close(fd)

    def __enter__(self) -> Self:
        self._require_open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            self.close()
        except JournalError:
            if exc is None:
                raise
            exc.add_note("Diagnostic journal cleanup could not be confirmed.")

    def close(self) -> None:
        """Release SQLite before the writer lock. Repeat close has no effect."""
        if self._fd is not None:
            try:
                self._db.close()
                os.close(self._fd)
            except sqlite3.Error, OSError:
                raise JournalError(JournalFailure.UNAVAILABLE) from None
            self._fd = None
            self._usable = False

    def _require_open(self) -> None:
        if not self._usable:
            # A closed resource is unavailable. A live invalidated handle
            # cannot establish transaction state until the owner reopens it.
            raise JournalError(
                JournalFailure.UNAVAILABLE if self._fd is None else JournalFailure.UNCERTAIN
            )

    @contextmanager
    def _read(self) -> Iterator[None]:
        self._require_open()
        try:
            yield
        except sqlite3.Error as exc:
            failure = _sqlite_failure(exc)
            if failure is JournalFailure.STRUCTURAL:
                self._usable = False
            raise JournalError(failure) from None

    def _rollback(self) -> bool:
        try:
            # SQLite may automatically roll back e.g. SQLITE_FULL.
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
        except sqlite3.Error:
            self._usable = False
            return False
        return True

    def _commit(self) -> None:
        self._db.execute("COMMIT")

    @contextmanager
    def _write(self) -> Iterator[None]:
        with self._read():
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except Exception as exc:
                if not self._rollback() and not (
                    isinstance(exc, sqlite3.Error)
                    and _sqlite_failure(exc) is JournalFailure.STRUCTURAL
                ):
                    # Preserve uncertain commitment and require owner-local
                    # reopening rather than retrying an unusable handle.
                    raise JournalError(JournalFailure.UNCERTAIN) from None
                raise
            except BaseException:
                self._rollback()
                raise
            try:
                self._commit()
            except Exception:
                # A lost return after real commit is indistinguishable here.
                # Require close/reopen before any further read or write.
                self._usable = False
                self._rollback()
                raise JournalError(JournalFailure.UNCERTAIN) from None
            except BaseException:
                self._usable = False
                self._rollback()
                raise

    def _usage(self) -> JournalUsage:
        row = self._db.execute(
            "SELECT pending_count, payload_bytes FROM journal_meta WHERE singleton=1"
        ).fetchone()
        if row is None:
            self._usable = False
            raise JournalError(JournalFailure.STRUCTURAL)
        return JournalUsage(*row)

    def usage(self) -> JournalUsage:
        """Read transactional logical occupancy. It excludes SQLite overhead."""
        with self._read():
            return self._usage()

    def _set_usage(self, usage: JournalUsage) -> None:
        self._db.execute(
            "UPDATE journal_meta SET pending_count=?, payload_bytes=? WHERE singleton=1",
            (usage.pending, usage.payload_bytes),
        )

    def _row(self, record_id: UUID) -> tuple[Any, ...] | None:
        return self._db.execute(
            f"SELECT {_ROW_FIELDS} FROM pending WHERE record_id=?", (str(record_id),)
        ).fetchone()

    @staticmethod
    def _checked(row: tuple[Any, ...]) -> JournalEntry:
        sequence, raw_id, version, payload, digest = row
        record_id = None
        try:
            record_id = UUID(raw_id)
            if version != FORMAT_VERSION or sha256(payload).digest() != digest:
                raise ValueError("Unrecognized version or payload integrity failure.")
            record = decode(payload)
            if str(record.record_id) != raw_id:
                raise ValueError("Stored record identity differs from its payload.")
        except ValueError, TypeError, AttributeError:
            raise JournalError(JournalFailure.RECORD_INTEGRITY, record_id) from None
        return JournalEntry(sequence, record)

    @staticmethod
    def _payload(record: PreparedDiagnostic) -> bytes:
        if type(record) is not PreparedDiagnostic or not _valid_id(record.record_id):
            raise JournalError(JournalFailure.INVALID)
        if record.reliability is not Reliability.IMPORTANT:
            raise JournalError(JournalFailure.INELIGIBLE, record.record_id)
        try:
            return encode(record)
        except ValueError, TypeError, AttributeError, OverflowError, RecursionError:
            raise JournalError(JournalFailure.INVALID, record.record_id) from None

    def _add(self, record: PreparedDiagnostic, usage: JournalUsage) -> JournalUsage:
        payload = self._payload(record)
        row = self._row(record.record_id)
        if row is not None:
            self._checked(row)
            if row[3] != payload:
                raise JournalError(JournalFailure.CONFLICT, record.record_id)
            return usage
        updated = JournalUsage(usage.pending + 1, usage.payload_bytes + len(payload))
        records_full = updated.pending > self._config.max_records
        bytes_full = updated.payload_bytes > self._config.max_payload_bytes
        if records_full or bytes_full:
            limits = tuple(
                limit
                for limit, exceeded in (
                    (JournalCapacityLimit.RECORD_COUNT, records_full),
                    (JournalCapacityLimit.PAYLOAD_BYTES, bytes_full),
                )
                if exceeded
            )
            raise JournalError(JournalFailure.CAPACITY, record.record_id, capacity_limits=limits)
        self._db.execute(
            "INSERT INTO pending(record_id,version,payload,digest) VALUES (?, ?, ?, ?)",
            (str(record.record_id), FORMAT_VERSION, payload, sha256(payload).digest()),
        )
        return updated

    def retain(self, record: PreparedDiagnostic) -> PersistenceAcknowledgement:
        """Retain or confirm one exact record using a FULL WAL transaction."""
        return self.retain_batch((record,))[0]

    def retain_batch(
        self, records: Sequence[PreparedDiagnostic]
    ) -> tuple[PersistenceAcknowledgement, ...]:
        """Retain a bounded batch atomically. Return evidence only after commit."""
        # Index at most the configured count, even for an unusual custom Sequence.
        count = len(records)
        if not 1 <= count <= self._config.max_batch_records:
            raise JournalError(JournalFailure.INVALID)
        batch = tuple(records[index] for index in range(count))
        with self._write():
            prior = self._usage()
            usage = prior
            for record in batch:
                usage = self._add(record, usage)
            if usage != prior:
                self._set_usage(usage)
            evidence = tuple(_durable(record.record_id) for record in batch)
        return evidence

    def inspect(self, record_id: UUID) -> JournalEntry | None:
        """Return one integrity-checked pending record, without retiring it."""
        if not _valid_id(record_id):
            raise JournalError(JournalFailure.INVALID)
        with self._read():
            row = self._row(record_id)
            return None if row is None else self._checked(row)

    def reconcile(self, record: PreparedDiagnostic) -> PersistenceAcknowledgement | None:
        """Confirm exact current retention, conflict or reliable absence.

        An unavailable journal produces UNCERTAIN. A reliably absent record
        may be retried with its original identity. No tombstones are queried.
        """
        payload = self._payload(record)
        try:
            with self._read():
                row = self._row(record.record_id)
                if row is None:
                    return None
                self._checked(row)
                if row[3] != payload:
                    raise JournalError(JournalFailure.CONFLICT, record.record_id)
                return _durable(record.record_id)
        except JournalError as exc:
            if exc.failure is JournalFailure.UNAVAILABLE:
                raise JournalError(JournalFailure.UNCERTAIN, record.record_id) from None
            raise

    def pending(self, *, limit: int, after: int = 0) -> tuple[JournalEntry, ...]:
        """Read a validated page in local sequence order, without deletion."""
        if (
            type(limit) is not int
            or not 1 <= limit <= self._config.max_batch_records
            or type(after) is not int
            or not 0 <= after <= 2**63 - 1
        ):
            raise JournalError(JournalFailure.INVALID)
        with self._read():
            with closing(
                self._db.execute(
                    f"SELECT {_ROW_FIELDS} FROM pending WHERE sequence > ? ORDER BY sequence LIMIT ?",
                    (after, limit),
                )
            ) as rows:
                return tuple(self._checked(row) for row in rows)

    def retire(
        self, record_id: UUID, evidence: PersistenceAcknowledgement
    ) -> PersistenceAcknowledgement | None:
        """Reclaim a verified pending row only after matching downstream evidence.

        Return confirmed retirement after commit. Reliable absence returns
        None and does not prove any previous persistence or retirement.
        """
        if (
            not _valid_id(record_id)
            or type(evidence) is not PersistenceAcknowledgement
            or evidence.record_id != record_id
            or evidence.status is not PersistenceStatus.PERSISTED
        ):
            raise JournalError(JournalFailure.INVALID)
        with self._write():
            row = self._row(record_id)
            if row is None:
                return None
            self._checked(row)
            usage = self._usage()
            self._db.execute("DELETE FROM pending WHERE record_id=?", (str(record_id),))
            self._set_usage(JournalUsage(usage.pending - 1, usage.payload_bytes - len(row[3])))
            retired = PersistenceAcknowledgement(
                record_id, PersistenceStatus.PERSISTED, journal_committed=True, journal_retired=True
            )
        return retired
