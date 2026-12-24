"""Application-facing operational diagnostics contract."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from logging import CRITICAL, DEBUG, ERROR, INFO, WARNING
from threading import TIMEOUT_MAX
from types import MappingProxyType
from typing import NotRequired, Protocol, TypedDict, cast
from uuid import UUID

type JSONValue = None | bool | int | float | str | list[JSONValue] | dict[str, JSONValue]


class Severity(IntEnum):
    """Standard severity, independent of operational reliability.

    DEBUG describes detailed troubleshooting. INFO reports ordinary operation
    or an expected transition. WARNING signals an abnormal condition without
    operation failure. ERROR denotes failed work or capability. CRITICAL
    signals a severe threat to continued operation or integrity.
    """

    DEBUG = DEBUG
    INFO = INFO
    WARNING = WARNING
    ERROR = ERROR
    CRITICAL = CRITICAL


class Delivery(StrEnum):
    """Legacy synchronous sink-call result. DELIVERED implies no durability."""

    DELIVERED = "delivered"
    FILTERED = "filtered"
    FAILED = "failed"


class StackFrame(TypedDict):
    function: str
    line: int


class ExceptionInfo(TypedDict):
    type: str
    details: NotRequired[str]
    stack: list[StackFrame]


class LogRecord(TypedDict):
    timestamp: str
    severity: str
    event: str
    component: str
    message: str
    correlation_id: NotRequired[str]
    context: NotRequired[dict[str, JSONValue]]
    service_instance: NotRequired[str]
    execution_node: NotRequired[str]
    software_revision: NotRequired[str]
    exception: NotRequired[ExceptionInfo]


class Reliability(StrEnum):
    """Producer classification. ROUTINE permits best effort.

    IMPORTANT identifies the journal-first pathway. Classification alone
    confers no durability and cannot be inferred from Severity.
    """

    ROUTINE = "routine"
    IMPORTANT = "important"


class SubmissionOutcome(StrEnum):
    """Pre-persistence result: handoff, policy exclusion, refusal or failure."""

    ACCEPTED = "accepted"
    FILTERED = "filtered"
    REJECTED = "rejected"
    FAILED = "failed"


class PersistenceStatus(StrEnum):
    """Persistence evidence for an accepted record.

    PENDING has no retention confirmation. DURABLE confirms independent journal
    retention. PERSISTED confirms downstream commit. UNCERTAIN means an
    attempt had an unknown outcome. LOST means known unrecoverability.
    """

    PENDING = "pending"
    DURABLE = "durable"
    PERSISTED = "persisted"
    UNCERTAIN = "uncertain"
    LOST = "lost"


class ConfirmationOutcome(StrEnum):
    """Outcome of observing evidence, distinct from the persistence evidence itself."""

    OBSERVED = "observed"
    TIMED_OUT = "timed_out"
    UNAVAILABLE = "unavailable"
    INVALID_BUDGET = "invalid_budget"
    FAILED = "failed"


def _validate_journal_evidence(
    status: PersistenceStatus | None, committed: bool, retired: bool
) -> None:
    if type(committed) is not bool or type(retired) is not bool:
        raise ValueError("Journal evidence must be boolean.")
    if committed and status in (None, PersistenceStatus.PENDING):
        raise ValueError("Pending or absent observations cannot establish journal commitment.")
    if retired and (
        not committed or status not in (PersistenceStatus.PERSISTED, PersistenceStatus.UNCERTAIN)
    ):
        raise ValueError("Retirement requires historical commitment and downstream confirmation.")


@dataclass(frozen=True, slots=True)
class PersistenceAcknowledgement:
    """Identity-bound evidence supplied by the responsible persistence component.

    The journal flags are established historical facts, independent of the
    latest status. DURABLE itself establishes journal commitment. Retirement
    requires matching downstream confirmation and committed journal history.
    The flags do not imply current physical media integrity.
    """

    record_id: UUID
    status: PersistenceStatus
    journal_committed: bool = False
    journal_retired: bool = False

    def __post_init__(self) -> None:
        if type(self.record_id) is not UUID or self.record_id.version != 4:
            raise ValueError("Acknowledgement requires a UUIDv4 record identity.")
        if type(self.status) is not PersistenceStatus:
            raise ValueError("Invalid persistence status.")
        _validate_journal_evidence(self.status, self.journal_committed, self.journal_retired)
        if self.status is PersistenceStatus.DURABLE:
            object.__setattr__(self, "journal_committed", True)


@dataclass(frozen=True, slots=True)
class ConfirmationResult:
    """One bounded observation, with independent historical journal facts.

    Timeout and unavailable evidence carry no journal facts and do not
    imply cancellation, loss or retirement.
    """

    record_id: UUID | None
    outcome: ConfirmationOutcome
    status: PersistenceStatus | None = None
    journal_committed: bool = False
    journal_retired: bool = False

    def __post_init__(self) -> None:
        _validate_journal_evidence(self.status, self.journal_committed, self.journal_retired)
        if self.status is PersistenceStatus.DURABLE:
            object.__setattr__(self, "journal_committed", True)
        if type(self.outcome) is not ConfirmationOutcome:
            raise ValueError("Invalid confirmation outcome.")
        if self.outcome is ConfirmationOutcome.OBSERVED:
            if (
                self.record_id is None
                or type(self.status) is not PersistenceStatus
                or self.status is PersistenceStatus.PENDING
            ):
                raise ValueError("Observed confirmation requires matching persistence evidence.")
        elif self.outcome is ConfirmationOutcome.TIMED_OUT:
            if self.record_id is None or self.status is not PersistenceStatus.PENDING:
                raise ValueError("Timed out confirmation can only report pending evidence.")
        elif self.status is not None:
            raise ValueError("Unavailable or failed confirmation carries no persistence evidence.")


class Confirmation(Protocol):
    """Borrowed observer of a single record with no downstream work on the wait path."""

    def wait(self, timeout: float) -> ConfirmationResult:
        """Observe published evidence within the validated budget in seconds."""
        ...


@dataclass(frozen=True, slots=True)
class SubmissionReceipt:
    """Immutable handoff result. Only ACCEPTED carries a public record identity.

    A receipt may hold a private observer of independently published evidence.
    Its handoff outcome and identity remain unchanged as evidence arrives.
    """

    outcome: SubmissionOutcome
    record_id: UUID | None = None
    _confirmation: Confirmation | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.outcome) is not SubmissionOutcome:
            raise ValueError("Invalid submission outcome.")
        if (self.outcome is SubmissionOutcome.ACCEPTED) != (self.record_id is not None):
            raise ValueError("Only accepted submissions carry a record identity.")
        if self.record_id is not None and (
            type(self.record_id) is not UUID or self.record_id.version != 4
        ):
            raise ValueError("A submission record identity must be UUIDv4.")
        if self.record_id is None and self._confirmation is not None:
            raise ValueError("An unadmitted record has no confirmation observer.")

    def confirm(self, *, timeout: float) -> ConfirmationResult:
        """Observe evidence with a finite seconds budget. Zero polls immediately.

        Invalid budgets report INVALID_BUDGET. Missing observers report
        UNAVAILABLE. Timeout reports pending evidence and never cancels the
        record or implies loss or an uncertain commit. Ordinary observation
        failures are contained. Process-control exceptions propagate.
        """
        if type(timeout) not in (int, float) or not 0 <= timeout <= TIMEOUT_MAX:
            return ConfirmationResult(self.record_id, ConfirmationOutcome.INVALID_BUDGET)
        if self._confirmation is None:
            return ConfirmationResult(self.record_id, ConfirmationOutcome.UNAVAILABLE)
        try:
            result = self._confirmation.wait(timeout)
            if not isinstance(result, ConfirmationResult) or result.record_id != self.record_id:
                raise ValueError("Confirmation does not match the submission receipt.")
        except Exception:
            return ConfirmationResult(self.record_id, ConfirmationOutcome.FAILED)
        return result


type FrozenJSONValue = (
    None | bool | int | float | str | tuple[FrozenJSONValue, ...] | Mapping[str, FrozenJSONValue]
)


@dataclass(frozen=True, slots=True)
class PreparedException:
    """Safe exception type, immutable function/line locations and reviewed details."""

    type: str
    stack: tuple[tuple[str, int], ...]
    details: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "stack", tuple((function, line) for function, line in self.stack))


def _freeze(value: FrozenJSONValue) -> FrozenJSONValue:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return cast(FrozenJSONValue, value)


@dataclass(frozen=True, slots=True, kw_only=True)
class PreparedDiagnostic:
    """Sanitized logical record. Transfers keep identity and occurrence information.

    The producer logger generates record_id. Timestamp is an ISO 8601 UTC
    occurrence observation. Context maps and arrays are read-only snapshots.
    Composition supplies execution metadata. None denotes absent optional
    data. There is no ordering or persistence guarantee in this type.
    """

    record_id: UUID
    severity: Severity
    reliability: Reliability
    event: str
    component: str
    timestamp: str
    message: str
    correlation_id: str | None = None
    context: Mapping[str, FrozenJSONValue] | None = None
    service_instance: str | None = None
    execution_node: str | None = None
    software_revision: str | None = None
    exception: PreparedException | None = None

    def __post_init__(self) -> None:
        if self.context is not None:
            snapshot = MappingProxyType({key: _freeze(item) for key, item in self.context.items()})
            object.__setattr__(self, "context", snapshot)


class OperationalLogger(Protocol):
    """Inject this producer contract explicitly. It does not perform persistence."""

    def submit(
        self,
        severity: Severity,
        *,
        reliability: Reliability,
        event: str,
        component: str,
        message: str,
        correlation_id: str | None = None,
        context: Mapping[str, JSONValue] | None = None,
        exception: Exception | None = None,
        exception_details: str | None = None,
        request_confirmation: bool = False,
    ) -> SubmissionReceipt:
        """Prepare and attempt immediate handoff using only caller-approved safe data.

        Severity and reliability are required classifications. Context is
        JSON-compatible and must stay stable while being copied. Optional
        confirmation subscribes to evidence independently of submission.
        No downstream I/O or wait for space is part of this contract.
        Ordinary preparation or admission failure returns FAILED.
        """
        ...
