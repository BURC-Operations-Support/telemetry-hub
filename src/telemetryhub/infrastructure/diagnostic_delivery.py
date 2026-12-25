"""L-C1 explicit delivery operations. No workers, scheduling or production wiring."""

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from enum import StrEnum
from time import monotonic
from types import MappingProxyType
from uuid import UUID, uuid4

from telemetryhub.diagnostic_delivery import (
    DeliveryOutcome,
    DeliveryRequest,
    DeliveryStatus,
    DiagnosticDestination,
    ExecutionFailure,
    RecordOutcome,
    validate_delivery_deadline,
)
from telemetryhub.diagnostic_journal import (
    DiagnosticJournal,
    JournalCapacityLimit,
    JournalError,
    JournalFailure,
)
from telemetryhub.infrastructure.diagnostic_admission import PendingDiagnostic, VolatileAdmission
from telemetryhub.operational_logging import (
    FrozenJSONValue,
    PersistenceAcknowledgement,
    PersistenceStatus,
    PreparedDiagnostic,
    Reliability,
)


def _limit(value: int) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("Delivery bounds must be positive integers.")
    return value


class DestinationExecutor:
    """Execute one request against a borrowed destination and nothing else.

    The injected clock shares the deadline's monotonic domain. The executor
    checks expiry before invoking I/O and never cancels an in-progress call.
    The adapter must enforce its own deadline. L-C2 owns worker separation.
    """

    def __init__(
        self,
        destination: DiagnosticDestination,
        *,
        limit: int,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._destination = destination
        self._limit = _limit(limit)
        self._clock = clock

    def execute(self, request: DeliveryRequest) -> DeliveryOutcome:
        """Return a bounded response without applying any producer or journal effect."""
        if len(request.records) > self._limit:
            raise ValueError("Delivery request exceeds the executor bound.")
        if not request.records:
            return DeliveryOutcome(request.attempt_id)
        try:
            if self._clock() >= request.deadline:
                return DeliveryOutcome(request.attempt_id, failure=ExecutionFailure.DEADLINE)
            outcome = self._destination.persist(request)
        except Exception:
            return DeliveryOutcome(request.attempt_id, failure=ExecutionFailure.UNAVAILABLE)
        if (
            type(outcome) is not DeliveryOutcome
            or type(outcome.records) is not tuple
            or len(outcome.records) > len(request.records)
            or type(outcome.attempt_id) is not UUID
            or any(
                type(result) is not RecordOutcome
                or type(result.record_id) is not UUID
                or type(result.status) is not DeliveryStatus
                or (
                    result.confirmed is not None
                    and type(result.confirmed) is not PreparedDiagnostic
                )
                for result in outcome.records
            )
            or (outcome.failure is not None and type(outcome.failure) is not ExecutionFailure)
        ):
            return DeliveryOutcome(request.attempt_id, failure=ExecutionFailure.MALFORMED)
        # DEADLINE is reserved for an executor check before invocation. An
        # adapter reporting timeout after invocation cannot prove noncommit.
        if outcome.failure is ExecutionFailure.DEADLINE:
            return DeliveryOutcome(request.attempt_id, failure=ExecutionFailure.UNAVAILABLE)
        return outcome


class Metric(StrEnum):
    """Process-local observations, with no persistent uniqueness or history claim."""

    JOURNAL_CONFIRMED = "journal_confirmed"
    JOURNAL_FAILURE = "journal_failure"
    DOWNSTREAM_CONFIRMED = "downstream_confirmed"
    DESTINATION_FAILURE = "destination_failure"
    DESTINATION_UNCERTAIN = "destination_uncertain"
    CONFLICT = "conflict"
    INVALID_OUTCOME = "invalid_outcome"
    ROUTINE_DISCARDED = "routine_discarded"
    RETIRED = "retired"
    RETIREMENT_FAILURE = "retirement_failure"
    ACKNOWLEDGEMENT_FAILURE = "acknowledgement_failure"


@dataclass(frozen=True, slots=True)
class FailureObservation:
    """Bounded diagnosis input with safe operation/category and optional identity."""

    operation: str
    category: str
    record_id: UUID | None = None
    capacity_limits: tuple[JournalCapacityLimit, ...] = ()


@dataclass(frozen=True, slots=True)
class DeliveryIssue:
    """Non-confirmation from the most recently resolved bounded attempt."""

    record_id: UUID
    status: DeliveryStatus


@dataclass(frozen=True, slots=True)
class DeliveryState:
    """Read-only current ownership and local observation counts, without content."""

    staged: tuple[UUID, ...]
    attempt_id: UUID | None
    attempt_size: int
    retirement_pending: tuple[UUID, ...]
    staging_failure: FailureObservation | None
    last_failure: FailureObservation | None
    issues: tuple[DeliveryIssue, ...]
    counts: Mapping[Metric, int]
    selection_failure: FailureObservation | None = None
    retirement_failure: FailureObservation | None = None
    attempt_deadline: float | None = None
    last_outcome_size: int = 0


@dataclass(frozen=True, slots=True)
class _Retirement:
    record: PreparedDiagnostic
    attempted: bool = False


def _exact_json(left: FrozenJSONValue, right: FrozenJSONValue) -> bool:
    # Python scalar equality conflates booleans and integers, and signed zeros.
    # Preserve exact typed prepared content independently of SQLite serialization.
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return left.keys() == right.keys() and all(
            _exact_json(value, right[key]) for key, value in left.items()
        )
    if type(left) is tuple and type(right) is tuple:
        return len(left) == len(right) and all(
            _exact_json(a, b) for a, b in zip(left, right, strict=True)
        )
    if type(left) is not type(right):
        return False
    if isinstance(left, float) and isinstance(right, float):
        return left.hex() == right.hex()
    return left == right


def _exact_record(actual: PreparedDiagnostic | None, expected: PreparedDiagnostic) -> bool:
    if type(actual) is not PreparedDiagnostic or actual != expected:
        return False
    if any(
        type(getattr(actual, field.name)) is not type(getattr(expected, field.name))
        for field in fields(PreparedDiagnostic)
    ):
        return False
    return _exact_json(actual.context, expected.context) and (
        actual.exception is None
        or (
            expected.exception is not None
            and _exact_json(actual.exception.stack, expected.exception.stack)
        )
    )


def _matches(
    record: PreparedDiagnostic,
    evidence: PersistenceAcknowledgement,
    status: PersistenceStatus,
    *,
    retired: bool = False,
) -> bool:
    return (
        type(evidence) is PersistenceAcknowledgement
        and evidence.record_id == record.record_id
        and evidence.status is status
        and evidence.journal_committed
        and evidence.journal_retired is retired
    )


class DeliveryCoordinator:
    """Synchronous, single-owner coordinator with no destination dependency.

    Borrow admission and a journal supplier. The owner supplies the same
    independently verified L-B resource on every call, even across an explicit
    close/reopen. Supplying does not acquire resources. Only this owner may
    perform journal retirement while the coordinator holds responsibility.
    The coordinator owns at most one important staging batch and one delivery
    attempt, including any unfinished retirements. It is not thread-safe.
    """

    def __init__(
        self,
        *,
        admission: VolatileAdmission,
        journal: Callable[[], DiagnosticJournal],
        staging_limit: int,
        delivery_limit: int,
    ) -> None:
        self._admission = admission
        self._journal = journal
        self._staging_limit = _limit(staging_limit)
        self._delivery_limit = _limit(delivery_limit)
        self._staged: list[PendingDiagnostic] = []
        self._needs_reconciliation = False
        self._staging_failure: FailureObservation | None = None
        self._attempt: DeliveryRequest | None = None
        self._routine: tuple[PendingDiagnostic, ...] = ()
        self._retirements: list[_Retirement] = []
        self._last_failure: FailureObservation | None = None
        self._issues: tuple[DeliveryIssue, ...] = ()
        self._last_outcome_size = 0
        self._selection_failure: FailureObservation | None = None
        self._retirement_failure: FailureObservation | None = None
        self._counts: Counter[Metric] = Counter()

    def state(self) -> DeliveryState:
        """Expose bounded immutable ownership and cumulative local observations."""
        attempt = self._attempt
        return DeliveryState(
            tuple(entry.record.record_id for entry in self._staged),
            attempt.attempt_id if attempt else None,
            len(attempt.records) if attempt else 0,
            tuple(work.record.record_id for work in self._retirements),
            self._staging_failure,
            self._last_failure,
            self._issues,
            MappingProxyType({metric: self._counts[metric] for metric in Metric}),
            self._selection_failure,
            self._retirement_failure,
            attempt.deadline if attempt else None,
            self._last_outcome_size,
        )

    def _problem(
        self, operation: str, exc: Exception, record_id: UUID | None = None
    ) -> FailureObservation:
        category = JournalFailure.UNCERTAIN
        limits: tuple[JournalCapacityLimit, ...] = ()
        if isinstance(exc, JournalError) and type(exc.failure) is JournalFailure:
            category = exc.failure
            if type(exc.record_id) is UUID:
                record_id = exc.record_id
            if (
                category is JournalFailure.CAPACITY
                and type(exc.capacity_limits) is tuple
                and len(exc.capacity_limits) <= len(JournalCapacityLimit)
                and all(type(limit) is JournalCapacityLimit for limit in exc.capacity_limits)
            ):
                limits = exc.capacity_limits
        if category is JournalFailure.CONFLICT:
            self._counts[Metric.CONFLICT] += 1
        observation = FailureObservation(operation, category.value, record_id, limits)
        self._last_failure = observation
        return observation

    def _publish(self, entry: PendingDiagnostic, evidence: PersistenceAcknowledgement) -> None:
        publisher = entry.acknowledgements
        if publisher is None:
            return
        try:
            if publisher.publish(evidence) is True:
                return
        except Exception:
            pass
        self._last_failure = FailureObservation(
            "publish", "acknowledgement_unavailable", entry.record.record_id
        )
        self._counts[Metric.ACKNOWLEDGEMENT_FAILURE] += 1

    def acquire_important(self) -> int:
        """Take one bounded batch into volatile staging without establishing durability."""
        if self._staged:
            return 0
        for _ in range(self._staging_limit):
            entry = self._admission.take(reliability=Reliability.IMPORTANT)
            if entry is None:
                break
            self._staged.append(entry)
        return len(self._staged)

    def retain_staged(self) -> int:
        """Try atomic journal retention without waiting for capacity or auto retrying."""
        if (
            not self._staged
            or self._needs_reconciliation
            or (self._staging_failure and self._staging_failure.category == JournalFailure.CONFLICT)
        ):
            return 0
        try:
            evidence = self._journal().retain_batch(tuple(entry.record for entry in self._staged))
            if (
                type(evidence) is not tuple
                or len(evidence) != len(self._staged)
                or not all(
                    _matches(entry.record, fact, PersistenceStatus.DURABLE)
                    for entry, fact in zip(self._staged, evidence, strict=True)
                )
            ):
                raise JournalError(JournalFailure.UNCERTAIN)
        except Exception as exc:
            self._counts[Metric.JOURNAL_FAILURE] += 1
            self._staging_failure = self._problem("retain", exc)
            self._needs_reconciliation = self._staging_failure.category == JournalFailure.UNCERTAIN
            return 0
        count = len(self._staged)
        for entry, fact in zip(self._staged, evidence, strict=True):
            self._publish(entry, fact)
        self._counts[Metric.JOURNAL_CONFIRMED] += count
        self._staged.clear()
        self._staging_failure = None
        return count

    def reconcile_staged(self) -> int:
        """Inspect every uncertain identity before releasing confirmed staging entries.

        Reliably absent records remain staged for an explicit retry. A known
        conflict freezes the unresolved batch for later authorized remediation.
        """
        if (
            not self._staged
            or not self._needs_reconciliation
            or (self._staging_failure and self._staging_failure.category == JournalFailure.CONFLICT)
        ):
            return 0
        confirmed: list[tuple[PendingDiagnostic, PersistenceAcknowledgement]] = []
        remaining: list[PendingDiagnostic] = []
        failure = None
        unresolved = False
        for entry in self._staged:
            try:
                fact = self._journal().reconcile(entry.record)
                if fact is not None:
                    if not _matches(entry.record, fact, PersistenceStatus.DURABLE):
                        raise JournalError(JournalFailure.UNCERTAIN)
                    confirmed.append((entry, fact))
                    continue
            except Exception as exc:
                self._counts[Metric.JOURNAL_FAILURE] += 1
                report = self._problem("reconcile_staging", exc, entry.record.record_id)
                if report.category != JournalFailure.CONFLICT:
                    unresolved = True
                if failure is None or report.category == JournalFailure.CONFLICT:
                    failure = report
            remaining.append(entry)
        for entry, fact in confirmed:
            self._publish(entry, fact)
        self._counts[Metric.JOURNAL_CONFIRMED] += len(confirmed)
        self._staged = remaining
        self._needs_reconciliation = unresolved
        self._staging_failure = failure
        return len(confirmed)

    def _prepare(
        self, records: tuple[PreparedDiagnostic, ...], deadline: float
    ) -> DeliveryRequest | None:
        if not records:
            return None
        identities = {record.record_id for record in records}
        attempt_id = uuid4()
        while attempt_id in identities:
            attempt_id = uuid4()
        request = DeliveryRequest(attempt_id, records, deadline)
        self._attempt = request
        return request

    def prepare_important(self, *, deadline: float, after: int = 0) -> DeliveryRequest | None:
        """Select a bounded journal page. The caller controls replay and its cursor."""
        validate_delivery_deadline(deadline)
        if self._attempt is not None:
            return None
        self._selection_failure = None
        try:
            entries = self._journal().pending(limit=self._delivery_limit, after=after)
            if len(entries) > self._delivery_limit or any(
                entry.record.reliability is not Reliability.IMPORTANT for entry in entries
            ):
                raise JournalError(JournalFailure.INVALID)
            # Do not retire the only proof of an unresolved staging commitment.
            # A previously retained record with known different content remains
            # deliverable when staging has a definite conflict.
            return self._prepare(
                tuple(
                    entry.record for entry in entries if not self._needed_by_staging(entry.record)
                ),
                deadline,
            )
        except Exception as exc:
            self._selection_failure = self._problem("prepare_important", exc)
            return None

    def _needed_by_staging(self, record: PreparedDiagnostic) -> bool:
        return any(
            entry.record.record_id == record.record_id
            and (self._needs_reconciliation or _exact_record(entry.record, record))
            for entry in self._staged
        )

    def discard_routine(self) -> int:
        """Definitively discard one bounded batch of routine entries before any invocation."""
        discarded = 0
        for _ in range(self._delivery_limit):
            entry = self._admission.take(reliability=Reliability.ROUTINE)
            if entry is None:
                break
            self._publish(
                entry, PersistenceAcknowledgement(entry.record.record_id, PersistenceStatus.LOST)
            )
            discarded += 1
        self._counts[Metric.ROUTINE_DISCARDED] += discarded
        return discarded

    def prepare_routine(self, *, deadline: float) -> DeliveryRequest | None:
        """Take only routine entries and hold their publication references for this attempt."""
        validate_delivery_deadline(deadline)
        if self._attempt is not None:
            return None
        routine: list[PendingDiagnostic] = []
        ids: set[UUID] = set()
        for _ in range(self._delivery_limit):
            entry = self._admission.take(reliability=Reliability.ROUTINE)
            if entry is None:
                break
            record_id = entry.record.record_id
            if record_id in ids:
                self._counts[Metric.ROUTINE_DISCARDED] += 1
                self._last_failure = FailureObservation("prepare_routine", "duplicate", record_id)
                continue
            ids.add(record_id)
            routine.append(entry)
        request = self._prepare(tuple(entry.record for entry in routine), deadline)
        self._routine = tuple(routine)
        return request

    @staticmethod
    def _validate(
        request: DeliveryRequest, outcome: DeliveryOutcome
    ) -> dict[UUID, DeliveryStatus] | None:
        if type(outcome.records) is not tuple or len(outcome.records) > len(request.records):
            return None
        if outcome.failure is not None:
            if (
                type(outcome.failure) is not ExecutionFailure
                or outcome.records
                or outcome.failure not in (ExecutionFailure.DEADLINE, ExecutionFailure.UNAVAILABLE)
            ):
                return None
            status = (
                DeliveryStatus.TRANSIENT_FAILURE
                if outcome.failure is ExecutionFailure.DEADLINE
                else DeliveryStatus.UNCERTAIN
            )
            return dict.fromkeys((record.record_id for record in request.records), status)
        expected = {record.record_id: record for record in request.records}
        reports: dict[UUID, DeliveryStatus] = {}
        for result in outcome.records:
            if (
                type(result) is not RecordOutcome
                or type(result.record_id) is not UUID
                or result.record_id not in expected
                or result.record_id in reports
                or type(result.status) is not DeliveryStatus
            ):
                return None
            if result.status is DeliveryStatus.CONFIRMED:
                original = expected[result.record_id]
                if not _exact_record(result.confirmed, original):
                    return None
            elif result.confirmed is not None:
                return None
            reports[result.record_id] = result.status
        return reports

    def apply_outcome(self, outcome: DeliveryOutcome, *, defer_retirement: bool = False) -> bool:
        """Validate once, apply individual evidence, and try only authorized retirements.

        A matching malformed response resolves the attempt as uncertain. A stale
        response cannot resolve the current attempt or change any record.
        Deferred retirement holds the same attempt and confirmation evidence.
        """
        attempt = self._attempt
        if (
            attempt is None
            or self._retirements
            or type(outcome) is not DeliveryOutcome
            or type(outcome.attempt_id) is not UUID
            or outcome.attempt_id != attempt.attempt_id
        ):
            self._counts[Metric.INVALID_OUTCOME] += 1
            self._last_failure = FailureObservation("apply", "stale_or_unmatched")
            return False
        try:
            reports = self._validate(attempt, outcome)
        except Exception:
            reports = None
        if reports is None:
            self._counts[Metric.INVALID_OUTCOME] += 1
            self._last_failure = FailureObservation("apply", "malformed")
        elif outcome.failure is not None:
            self._last_failure = FailureObservation("execute", outcome.failure.value)

        issues = []
        for index, record in enumerate(attempt.records):
            status = (reports or {}).get(record.record_id, DeliveryStatus.UNCERTAIN)
            if status is DeliveryStatus.CONFIRMED:
                self._counts[Metric.DOWNSTREAM_CONFIRMED] += 1
                if self._routine:
                    self._publish(
                        self._routine[index],
                        PersistenceAcknowledgement(record.record_id, PersistenceStatus.PERSISTED),
                    )
                else:
                    self._retirements.append(_Retirement(record))
                continue
            issues.append(DeliveryIssue(record.record_id, status))
            if status is DeliveryStatus.UNCERTAIN:
                self._counts[Metric.DESTINATION_UNCERTAIN] += 1
                if self._routine:
                    self._publish(
                        self._routine[index],
                        PersistenceAcknowledgement(record.record_id, PersistenceStatus.UNCERTAIN),
                    )
            else:
                self._counts[
                    Metric.CONFLICT
                    if status is DeliveryStatus.CONFLICT
                    else Metric.DESTINATION_FAILURE
                ] += 1
                if self._routine:
                    self._counts[Metric.ROUTINE_DISCARDED] += 1
                    self._publish(
                        self._routine[index],
                        PersistenceAcknowledgement(record.record_id, PersistenceStatus.LOST),
                    )
        self._issues = tuple(issues)
        self._last_outcome_size = len(attempt.records)
        self._routine = ()
        if not self._retirements:
            self._attempt = None
        elif not defer_retirement:
            self.reconcile_retirement()
        return reports is not None

    def abandon_attempt(self, attempt_id: UUID) -> bool:
        """Explicitly finish a missing response as uncertain, without retiring records."""
        return self.apply_outcome(DeliveryOutcome(attempt_id))

    def reconcile_retirement(self) -> int:
        """Inspect outstanding confirmations and retry retirement without destination I/O.

        Reliable absence closes responsibility only after this owner actually
        invoked authorized retirement against the same journal resource.
        """
        self._retirement_failure = None
        remaining: list[_Retirement] = []
        retired = 0
        for work in self._retirements:
            record = work.record
            try:
                journal = self._journal()
                present = journal.reconcile(record)
                if present is None:
                    if not work.attempted:
                        raise JournalError(JournalFailure.UNCERTAIN, record.record_id)
                else:
                    if not _matches(record, present, PersistenceStatus.DURABLE):
                        raise JournalError(JournalFailure.UNCERTAIN, record.record_id)
                    work = _Retirement(record, attempted=True)
                    evidence = journal.retire(
                        record.record_id,
                        PersistenceAcknowledgement(
                            record.record_id, PersistenceStatus.PERSISTED, journal_committed=True
                        ),
                    )
                    if evidence is None or not _matches(
                        record, evidence, PersistenceStatus.PERSISTED, retired=True
                    ):
                        raise JournalError(JournalFailure.UNCERTAIN, record.record_id)
                retired += 1
            except Exception as exc:
                self._counts[Metric.RETIREMENT_FAILURE] += 1
                problem = self._problem("retire", exc, record.record_id)
                # A later ordinary refusal must not hide an invalidated
                # connection. Permanent findings still take precedence.
                recoverable_without_reopen = (
                    JournalFailure.UNAVAILABLE,
                    JournalFailure.STORAGE_FULL,
                )
                if (
                    self._retirement_failure is None
                    or self._retirement_failure.category in recoverable_without_reopen
                    or (
                        self._retirement_failure.category == JournalFailure.UNCERTAIN
                        and problem.category not in recoverable_without_reopen
                    )
                ):
                    self._retirement_failure = problem
                remaining.append(work)
        self._counts[Metric.RETIRED] += retired
        self._retirements = remaining
        if retired and not remaining:
            self._attempt = None
        return retired
