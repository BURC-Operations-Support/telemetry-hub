"""In-process admission and passive acknowledgement for operational diagnostics."""

from collections import deque
from dataclasses import dataclass, replace
from enum import Enum
from threading import Condition, Event, Lock
from typing import Protocol
from uuid import UUID

from telemetryhub.operational_logging import (
    ConfirmationOutcome,
    ConfirmationResult,
    PersistenceAcknowledgement,
    PersistenceStatus,
    PreparedDiagnostic,
    Reliability,
)


class AdmissionOutcome(Enum):
    """The admission collaborator either took ownership or refused the entry."""

    ACCEPTED = "accepted"
    REJECTED = "rejected"


class AcknowledgementPublisher(Protocol):
    """Consumer-side port for trusted evidence. It neither performs nor proves writes."""

    def publish(self, acknowledgement: PersistenceAcknowledgement) -> bool:
        """Publish matching evidence. False means it was refused."""
        ...


@dataclass(frozen=True, slots=True)
class PendingDiagnostic:
    """Immutable record with an optional, separately owned observation channel."""

    record: PreparedDiagnostic
    acknowledgements: AcknowledgementPublisher | None = None


class DiagnosticAdmission(Protocol):
    """Borrowed in-process handoff boundary, independently substitutable.

    A successful return transfers precisely one entry to the collaborator.
    A refusal or ordinary exception must leave ownership with the caller.
    Implementations must have bounded resource usage and must not wait for
    space, call downstream sinks, or invoke producer logging.
    """

    def admit(self, entry: PendingDiagnostic) -> AdmissionOutcome:
        """Attempt immediate admission and report whether ownership transferred."""
        ...


@dataclass(frozen=True, slots=True)
class AdmissionSnapshot:
    """One coherent view of occupancy and cumulative capacity rejections."""

    pending: int
    routine_pending: int
    capacity_rejections: int
    important_free: int | None = None
    routine_free: int | None = None


class VolatileAdmission:
    """Bounded FIFO for threads in one process. The composition root owns it.

    Capacity counts queued records, not bytes or work removed by a consumer.
    At least one slot must be protected from routine records. Important entries
    may use any remaining slot. A short lock guards the queue and counters.
    There are no worker threads, callbacks, sink operations or waits for space.
    A separate event wakes the sole consumer after successful admission.
    """

    def __init__(self, *, capacity: int, important_reserve: int) -> None:
        if (
            type(capacity) is not int
            or type(important_reserve) is not int
            or not 1 <= important_reserve <= capacity
        ):
            raise ValueError("Require explicit integer capacity and 1 <= reserve <= capacity.")
        self._capacity = capacity
        self._routine_limit = capacity - important_reserve
        self._entries: deque[PendingDiagnostic] = deque()
        self._routine_pending = 0
        self._capacity_rejections = 0
        self._lock = Lock()
        self._consumer_ready = Event()

    @property
    def consumer_ready(self) -> Event:
        """Wake hint for the sole concurrent consumer of this admission instance.

        The consumer clears before inspecting work. Producers signal only
        after ownership is stored and the admission lock has been released.
        """
        return self._consumer_ready

    def admit(self, entry: PendingDiagnostic) -> AdmissionOutcome:
        """Transfer ownership without eviction, or count and report capacity refusal."""
        reliability = entry.record.reliability
        if type(reliability) is not Reliability:
            raise ValueError("Prepared diagnostics must have an explicit reliability class.")
        routine = reliability is Reliability.ROUTINE
        with self._lock:
            if len(self._entries) == self._capacity or (
                routine and self._routine_pending == self._routine_limit
            ):
                self._capacity_rejections += 1
                return AdmissionOutcome.REJECTED
            self._entries.append(entry)
            self._routine_pending += routine
        self._consumer_ready.set()
        return AdmissionOutcome.ACCEPTED

    def take(self, *, reliability: Reliability | None = None) -> PendingDiagnostic | None:
        """Transfer the next overall or next matching entry without waiting.

        Filtering preserves FIFO within each class and leaves the other class
        queued. Selection is bounded by configured capacity under the existing
        lock and creates no work outside admission. A take frees a slot and
        transfers responsibility, without acknowledging persistence.
        """
        if reliability is not None and type(reliability) is not Reliability:
            raise ValueError("Invalid dequeue reliability class.")
        with self._lock:
            if reliability is None:
                if not self._entries:
                    return None
                entry = self._entries.popleft()
            else:
                for index, entry in enumerate(self._entries):
                    if entry.record.reliability is reliability:
                        del self._entries[index]
                        break
                else:
                    return None
            self._routine_pending -= entry.record.reliability is Reliability.ROUTINE
            return entry

    def snapshot(self) -> AdmissionSnapshot:
        """Read occupancy and capacity refusal counts under the admission lock."""
        with self._lock:
            free = self._capacity - len(self._entries)
            return AdmissionSnapshot(
                len(self._entries),
                self._routine_pending,
                self._capacity_rejections,
                free,
                min(free, self._routine_limit - self._routine_pending),
            )


class _ConfirmationChannel:
    """Per-record passive evidence channel, with no registry or worker.

    The producer receipt observes this channel. A separately composed
    consumer publishes evidence after the relevant acknowledgement boundary.
    The latest matching observation can update status. Established commitment
    and retirement facts are retained. The channel does not define downstream
    retry or reconciliation policy.
    """

    def __init__(self, record_id: UUID) -> None:
        self._record_id = record_id
        self._evidence = PersistenceAcknowledgement(record_id, PersistenceStatus.PENDING)
        self._changed = Condition()

    def publish(self, acknowledgement: PersistenceAcknowledgement) -> bool:
        """Accept only well-typed evidence matching this exact record identity."""
        if (
            type(acknowledgement) is not PersistenceAcknowledgement
            or type(acknowledgement.record_id) is not UUID
            or acknowledgement.record_id != self._record_id
            or type(acknowledgement.status) is not PersistenceStatus
        ):
            return False
        with self._changed:
            prior = self._evidence
            if (
                acknowledgement.journal_retired
                and not prior.journal_retired
                and (acknowledgement.status is not PersistenceStatus.PERSISTED)
            ):
                return False
            try:
                self._evidence = replace(
                    acknowledgement,
                    journal_committed=prior.journal_committed or acknowledgement.journal_committed,
                    journal_retired=prior.journal_retired or acknowledgement.journal_retired,
                )
            except ValueError:
                return False
            self._changed.notify_all()
        return True

    def wait(self, timeout: float) -> ConfirmationResult:
        """Observe nonpending evidence or return PENDING at the finite deadline.

        The receipt validates the budget. Condition.wait_for uses a monotonic
        deadline and releases the lock while waiting. No external I/O, worker
        allocation, or cancellation is involved.
        """
        with self._changed:
            observed = self._changed.wait_for(
                lambda: self._evidence.status is not PersistenceStatus.PENDING, timeout
            )
            outcome = ConfirmationOutcome.OBSERVED if observed else ConfirmationOutcome.TIMED_OUT
            evidence = self._evidence
            return ConfirmationResult(
                self._record_id,
                outcome,
                evidence.status,
                evidence.journal_committed,
                evidence.journal_retired,
            )
