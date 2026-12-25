"""Application-facing retention contract for important operational diagnostics.

Injected consumers use this port after volatile handoff. It has no storage
driver dependency and never interprets diagnostic meaning or schedules work.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from telemetryhub.operational_logging import PersistenceAcknowledgement, PreparedDiagnostic


class JournalFailure(StrEnum):
    """Safe outcome classification. UNCERTAIN never implies loss or success."""

    INVALID = "invalid"
    INELIGIBLE = "ineligible"
    CAPACITY = "capacity"  # Configured pending-record or payload-byte limit.
    STORAGE_FULL = "storage_full"  # Physical SQLite allocation refusal.
    RECORD_TOO_LARGE = "record_too_large"  # SQLite representation limit.
    CONFLICT = "conflict"
    RECORD_INTEGRITY = "record_integrity"
    STRUCTURAL = "structural"
    INCOMPATIBLE = "incompatible"
    IDENTITY = "identity"
    UNAVAILABLE = "unavailable"
    UNCERTAIN = "uncertain"
    EXISTS = "exists"
    MISSING = "missing"


class JournalCapacityLimit(StrEnum):
    """Configured dimensions that rejected a logical admission."""

    RECORD_COUNT = "record_count"
    PAYLOAD_BYTES = "payload_bytes"


class JournalError(RuntimeError):
    """Expose failure class and an affected record identity when safely known.

    Messages contain no paths, payloads, SQL diagnostics or original exceptions.
    """

    def __init__(
        self,
        failure: JournalFailure,
        record_id: UUID | None = None,
        *,
        capacity_limits: tuple[JournalCapacityLimit, ...] = (),
    ) -> None:
        super().__init__(failure.value)
        self.failure = failure
        self.record_id = record_id
        self.capacity_limits = capacity_limits


@dataclass(frozen=True, slots=True)
class JournalEntry:
    """Integrity-checked prepared record and local enumeration cursor."""

    sequence: int
    record: PreparedDiagnostic


@dataclass(frozen=True, slots=True)
class JournalUsage:
    """Logical pending count and serialized payload bytes, excluding overhead."""

    pending: int
    payload_bytes: int


class DiagnosticJournal(Protocol):
    """Borrowed, synchronous consumer port owned by composition.

    Calls may use storage and must stay off the producer stack. Composition
    configures bounds and lifecycle. Ordinary refusal/failure is JournalError.
    Implementations retain only IMPORTANT records and never evict them.
    """

    def retain(self, record: PreparedDiagnostic) -> PersistenceAcknowledgement:
        """Return durable evidence after retention, including exact idempotent repeats."""
        ...

    def retain_batch(
        self, records: Sequence[PreparedDiagnostic]
    ) -> tuple[PersistenceAcknowledgement, ...]:
        """Retain a finite batch atomically. Evidence corresponds to input order."""
        ...

    def inspect(self, record_id: UUID) -> JournalEntry | None:
        """Return a validated pending entry, or None for reliable absence."""
        ...

    def reconcile(self, record: PreparedDiagnostic) -> PersistenceAcknowledgement | None:
        """Confirm exact pending retention, reliable absence, conflict or uncertainty."""
        ...

    def pending(self, *, limit: int, after: int = 0) -> tuple[JournalEntry, ...]:
        """Read at most limit records after the exclusive local cursor."""
        ...

    def retire(
        self, record_id: UUID, evidence: PersistenceAcknowledgement
    ) -> PersistenceAcknowledgement | None:
        """Retire with matching confirmed downstream evidence and return committed facts.

        None means no pending entry was removed and proves no historical
        outcome. No permanent tombstones are retained.
        """
        ...

    def usage(self) -> JournalUsage:
        """Return current logical occupancy."""
        ...
