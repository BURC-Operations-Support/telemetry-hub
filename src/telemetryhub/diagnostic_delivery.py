"""Application-facing, backend-independent diagnostic delivery messages."""

from dataclasses import dataclass
from enum import StrEnum
from math import inf
from typing import Protocol
from uuid import UUID

from telemetryhub.operational_logging import PreparedDiagnostic


class DeliveryStatus(StrEnum):
    """Individual destination observation for one attempt, without retry policy."""

    CONFIRMED = "confirmed"
    TRANSIENT_FAILURE = "transient_failure"
    UNCERTAIN = "uncertain"
    CONFLICT = "conflict"


class ExecutionFailure(StrEnum):
    """Safe whole-request observation when no individual response is available."""

    DEADLINE = "deadline"  # The executor did not call the destination.
    UNAVAILABLE = "unavailable"  # An ordinary exception may follow a real commit.
    MALFORMED = "malformed"


def validate_delivery_deadline(deadline: float) -> None:
    """Require a finite absolute deadline in the participants' monotonic clock."""
    if type(deadline) not in (float, int) or not 0 <= deadline < inf:
        raise ValueError("Delivery requires a finite nonnegative monotonic deadline.")


@dataclass(frozen=True, slots=True)
class DeliveryRequest:
    """One attempt on a tuple of existing immutable records.

    Coordinator and executor enforce their injected batch bounds. Replays
    preserve record identities and content, and generate a new attempt ID.
    Deadline is absolute in the executor's monotonic time domain.
    """

    attempt_id: UUID
    records: tuple[PreparedDiagnostic, ...]
    deadline: float

    def __post_init__(self) -> None:
        validate_delivery_deadline(self.deadline)
        if type(self.attempt_id) is not UUID or self.attempt_id.version != 4:
            raise ValueError("Expected a UUIDv4 delivery attempt identity.")
        if type(self.records) is not tuple:
            raise ValueError("Delivery records must be an immutable tuple.")
        ids = set()
        for record in self.records:
            if (
                type(record) is not PreparedDiagnostic
                or type(record.record_id) is not UUID
                or record.record_id.version != 4
                or record.record_id == self.attempt_id
                or record.record_id in ids
            ):
                raise ValueError("Invalid or duplicate delivery record identity.")
            ids.add(record.record_id)


@dataclass(frozen=True, slots=True)
class RecordOutcome:
    """CONFIRMED carries the actual committed prepared record as content evidence.

    For other reports, confirmed is absent. The coordinator verifies the
    exact current request before this report has any application effect.
    """

    record_id: UUID
    status: DeliveryStatus
    confirmed: PreparedDiagnostic | None = None


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    """A bounded immutable tuple of individual reports or a request-wide failure."""

    attempt_id: UUID
    records: tuple[RecordOutcome, ...] = ()
    failure: ExecutionFailure | None = None

    def __post_init__(self) -> None:
        if type(self.records) is not tuple:
            raise ValueError("Delivery outcomes must be an immutable tuple.")


class DiagnosticDestination(Protocol):
    """Borrowed destination port, exclusively used by its executor owner.

    Implementations honor the operation deadline and report uncertainty if
    commitment is unknown. CONFIRMED requires genuine authoritative commit or
    an independently verified exact existing record. Identity alone does not
    establish content equality. Idempotent replays never create duplicates.
    """

    def persist(self, request: DeliveryRequest) -> DeliveryOutcome:
        """Persist a bounded request with independent per-record outcomes."""
        ...
