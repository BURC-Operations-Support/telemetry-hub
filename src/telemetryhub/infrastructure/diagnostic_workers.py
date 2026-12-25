"""L-C2 owning execution contexts for L-C1, with explicit delivery opportunities."""

from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass, replace
from math import isfinite
from queue import Empty, Full, Queue
from random import random
from threading import TIMEOUT_MAX, Event, Lock, Thread
from time import monotonic
from typing import Literal
from uuid import UUID

from telemetryhub.config import DiagnosticDeliveryConfig
from telemetryhub.diagnostic_delivery import (
    DeliveryOutcome,
    DeliveryRequest,
    DiagnosticDestination,
    ExecutionFailure,
    validate_delivery_deadline,
)
from telemetryhub.diagnostic_journal import DiagnosticJournal, JournalError, JournalFailure
from telemetryhub.infrastructure.diagnostic_admission import AdmissionSnapshot, VolatileAdmission
from telemetryhub.infrastructure.diagnostic_delivery import (
    DeliveryCoordinator,
    DeliveryState,
    DestinationExecutor,
    Metric,
    _limit,
)
from telemetryhub.infrastructure.diagnostic_schedule import (
    DeliverySchedule,
    ScheduleState,
    deadline_after,
)
from telemetryhub.operational_logging import Reliability

Role = Literal["coordinator", "destination"]
WorkerFailure = Literal["start", "acquisition", "execution"]


@dataclass(frozen=True, slots=True)
class WorkerState:
    """Last published execution and resource-boundary observations for one owner.

    Finished means the owner left its cleanup boundary. Use wait_terminated
    for verified thread termination. Cleanup failure leaves release unproven.
    """

    running: bool = False
    finished: bool = False
    failure: WorkerFailure | None = None
    cleanup_failed: bool = False


@dataclass(frozen=True, slots=True)
class TerminationResult:
    """Overall wait result, independent of outstanding diagnostic work."""

    terminated: bool
    failed: bool


@dataclass(frozen=True, slots=True)
class DeliveryProgress:
    """Latest verified progress and timing of the last matched destination outcome."""

    retained_at: float | None = None
    confirmed_since: float | None = None
    retired_at: float | None = None
    destination_outcome_since: float | None = None


@dataclass(frozen=True, slots=True)
class WorkerSnapshot:
    """Immutable safe observations. Queues and admission are sampled independently.

    Coordinator state is the last published owner snapshot. Mailbox occupancy,
    lifecycle flags and coordinator state can describe different instants.
    """

    started: bool
    stop_requested: bool
    journal: WorkerState
    destination: WorkerState
    coordinator: DeliveryState
    request_pending: int
    outcome_pending: int
    request_blocked: bool
    outcome_blocked: bool
    mailbox_failures: tuple[int, int]
    admission_pending: int
    attempt_reliability: Reliability | None
    schedule: ScheduleState | None = None
    admission: AdmissionSnapshot | None = None
    progress: DeliveryProgress = DeliveryProgress()

    @property
    def unresolved_volatile(self) -> bool:
        """Identify observed volatile ownership, including an unanswered routine attempt."""
        return bool(
            self.admission_pending
            or self.coordinator.staged
            or self.attempt_reliability is Reliability.ROUTINE
        )


@dataclass(frozen=True, slots=True)
class _Opportunity:
    reliability: Reliability
    deadline: float
    after: int


class DeliveryWorkers:
    """Compose one journal owner and one destination owner on explicit start.

    Pass factories for owner-local context managers. The journal factory
    reopens the same explicitly configured and identity-verified L-B resource
    every time. The admission instance must have this sole consumer.
    Without a scheduling configuration, delivery and retries require explicit offers.
    With one, the coordinator owns autonomous delivery and journal retry eligibility.
    Producer submissions wake
    bounded new important retention through the admission's separate event.

    Calls from the lifecycle owner only manipulate control flags and snapshots.
    Worker-owned resources and the coordinator are inaccessible through this
    API. Instances are single-use. Stop preserves unresolved ownership and
    leaves any future replay or shutdown drain policy to composition.
    """

    def __init__(
        self,
        *,
        admission: VolatileAdmission,
        journal_resource: Callable[[], AbstractContextManager[DiagnosticJournal]],
        destination_resource: Callable[[], AbstractContextManager[DiagnosticDestination]],
        staging_limit: int,
        delivery_limit: int,
        clock: Callable[[], float] = monotonic,
        schedule: DiagnosticDeliveryConfig | None = None,
        randomness: Callable[[], float] = random,
    ) -> None:
        self._admission = admission
        self._journal_resource = journal_resource
        self._destination_resource = destination_resource
        self._delivery_limit = _limit(delivery_limit)
        self._clock = clock
        self._schedule = DeliverySchedule.create(schedule, randomness) if schedule else None
        self._schedule_view = self._schedule.state() if self._schedule else None
        self._requests: Queue[DeliveryRequest] = Queue(maxsize=1)
        self._outcomes: Queue[DeliveryOutcome] = Queue(maxsize=1)
        self._journal_ready = admission.consumer_ready
        self._destination_ready = Event()
        # Short control/publication lock. Queue operations nested in it are
        # nonblocking. No resource factories, dependency calls or joins here.
        self._lock = Lock()
        self._started = False
        self._stop = False
        self._threads: dict[Role, Thread] = {}
        self._workers: dict[Role, WorkerState] = {
            "coordinator": WorkerState(),
            "destination": WorkerState(),
        }
        self._offer: _Opportunity | None = None
        self._retry = False
        self._reopen = False
        self._request_blocked = False
        self._outcome_blocked = False
        self._request_failures = 0
        self._outcome_failures = 0
        self._attempt_reliability: Reliability | None = None
        self._progress = DeliveryProgress()
        self._executing_attempt: tuple[UUID, float | None] | None = None

        # These references retain unresolved bounded ownership after worker
        # exit. Only their owning worker accesses them after start.
        self._journal: DiagnosticJournal | None = None
        self._coordinator = DeliveryCoordinator(
            admission=admission,
            journal=self._borrow_journal,
            staging_limit=staging_limit,
            delivery_limit=self._delivery_limit,
        )
        self._view = self._coordinator.state()
        self._unpublished_outcome: DeliveryOutcome | None = None

    def start(self) -> bool:
        """Authorize one start, returning false on repeated or stopped instances.

        Acquisition failures appear in worker observations. A successful call
        establishes the single start decision and conveys no resource readiness.
        """
        with self._lock:
            if self._started or self._stop:
                return False
            self._started = True
            for role in ("coordinator", "destination"):
                thread = Thread(
                    target=self._run, args=(role,), name=f"diagnostic-{role}", daemon=False
                )
                try:
                    thread.start()
                except RuntimeError:
                    self._workers[role] = WorkerState(finished=True, failure="start")
                else:
                    self._threads[role] = thread
        self._journal_ready.set()
        return True

    def request_stop(self) -> None:
        """Stop authorizing work. Wake both workers even if the destination is blocked.

        The owners finish current calls. Queued or unresolved work can remain
        observable, including outcomes published after the coordinator exits.
        """
        with self._lock:
            self._stop = True
        self._journal_ready.set()
        self._destination_ready.set()

    def wait_terminated(self, timeout: float) -> TerminationResult:
        """Join owned workers using one finite overall budget in seconds.

        Zero polls actual termination. A true terminated field conveys no
        inference about drainage or resource release if cleanup failed.
        """
        if type(timeout) not in (int, float) or not 0 <= timeout <= TIMEOUT_MAX:
            raise ValueError("Termination requires a finite supported nonnegative budget.")
        deadline = monotonic() + timeout
        with self._lock:
            decided = self._started or self._stop
            threads = tuple(self._threads.values())
        for thread in threads:
            thread.join(min(timeout, max(0.0, deadline - monotonic())))
        terminated = decided and all(not thread.is_alive() for thread in threads)
        with self._lock:
            failed = any(
                worker.failure or worker.cleanup_failed for worker in self._workers.values()
            )
        return TerminationResult(terminated, failed)

    def offer_delivery(self, reliability: Reliability, *, deadline: float, after: int = 0) -> bool:
        """Authorize at most one class-specific selection, without a work queue.

        False means no authorization was stored. True does not promise
        selection (there may be no eligible records) or downstream success.
        Autonomous instances do not accept per-operation offers.
        The absolute deadline uses the injected executor clock's domain.
        """
        validate_delivery_deadline(deadline)
        if (
            type(reliability) is not Reliability
            or type(after) is not int
            or after < 0
            or (reliability is Reliability.ROUTINE and after != 0)
        ):
            raise ValueError("Expected an explicit reliability and valid journal cursor.")
        with self._lock:
            if (
                self._schedule is not None
                or not self._started
                or self._stop
                or self._offer is not None
                or self._view.attempt_id is not None
                or any(worker.finished for worker in self._workers.values())
            ):
                return False
            self._offer = _Opportunity(reliability, deadline, after)
        self._journal_ready.set()
        return True

    def retry_journal(self, *, reopen: bool = False) -> bool:
        """Coalesce one explicit local retry, with optional owner-local reopening.

        The factory must verify the same journal identity. The owner tries
        retirement reconciliation and staged reconciliation or retention at
        most once in this pass. Autonomous instances use the configured policy.
        This operation never retries the destination.
        """
        if type(reopen) is not bool:
            raise ValueError("Reopening must be explicitly enabled.")
        with self._lock:
            if (
                self._schedule is not None
                or not self._started
                or self._stop
                or self._workers["coordinator"].finished
            ):
                return False
            self._retry = True
            self._reopen |= reopen
        self._journal_ready.set()
        return True

    def state(self) -> WorkerSnapshot:
        """Copy bounded observations without touching owner-local resources."""
        admission = self._admission.snapshot()
        with self._lock:
            return WorkerSnapshot(
                self._started,
                self._stop,
                self._workers["coordinator"],
                self._workers["destination"],
                self._view,
                self._requests.qsize(),
                self._outcomes.qsize(),
                self._request_blocked,
                self._outcome_blocked,
                (self._request_failures, self._outcome_failures),
                admission.pending,
                self._attempt_reliability,
                self._schedule_view,
                admission,
                self._progress,
            )

    def _borrow_journal(self) -> DiagnosticJournal:
        if self._journal is None:
            raise JournalError(JournalFailure.UNAVAILABLE)
        return self._journal

    def _run(self, role: Role) -> None:
        resources = ExitStack()
        phase: WorkerFailure = "acquisition"
        completed = False
        try:
            if role == "coordinator":
                self._journal = resources.enter_context(self._journal_resource())
                phase = "execution"
                self._mark_running(role)
                self._coordinate(resources)
            else:
                destination = resources.enter_context(self._destination_resource())
                phase = "execution"
                self._mark_running(role)
                self._execute(
                    DestinationExecutor(destination, limit=self._delivery_limit, clock=self._clock)
                )
            completed = True
        except Exception:
            # Exceptions can carry private paths, record content and credentials.
            pass
        finally:
            if role == "coordinator":
                self._journal = None
                try:
                    self._publish_view()
                except Exception:
                    completed = False
            cleanup_succeeded = False
            try:
                resources.close()
                cleanup_succeeded = True
            except Exception:
                pass
            finally:
                with self._lock:
                    previous = self._workers[role]
                    self._workers[role] = WorkerState(
                        finished=True,
                        failure=previous.failure if completed else phase,
                        cleanup_failed=previous.cleanup_failed or not cleanup_succeeded,
                    )
                self._journal_ready.set()

    def _mark_running(self, role: Role) -> None:
        with self._lock:
            self._workers[role] = replace(self._workers[role], running=True)

    def _observation_time(self) -> float | None:
        """Optional instrumentation must preserve existing owner operation results."""
        try:
            now = self._clock()
            return float(now) if type(now) in (int, float) and isfinite(now) else None
        except Exception:
            return None

    def _publish_view(
        self, reliability: Reliability | None = None, *, resolved_attempt: UUID | None = None
    ) -> DeliveryState:
        view = self._coordinator.state()
        # This method and changes to the coordinator view have one writer.
        before = self._view.counts
        retained = view.counts[Metric.JOURNAL_CONFIRMED] > before[Metric.JOURNAL_CONFIRMED]
        retired = view.counts[Metric.RETIRED] > before[Metric.RETIRED]
        confirmed = view.counts[Metric.DOWNSTREAM_CONFIRMED] > before[Metric.DOWNSTREAM_CONFIRMED]
        observed_at = self._observation_time() if retained or retired else None
        with self._lock:
            if retained or retired or resolved_attempt is not None:
                executed = self._executing_attempt
                outcome_since = (
                    executed[1] if executed and executed[0] == resolved_attempt else None
                )
                self._progress = DeliveryProgress(
                    observed_at if retained else self._progress.retained_at,
                    outcome_since if confirmed else self._progress.confirmed_since,
                    observed_at if retired else self._progress.retired_at,
                    outcome_since
                    if resolved_attempt is not None
                    else self._progress.destination_outcome_since,
                )
            self._view = view
            if view.attempt_id is None:
                self._attempt_reliability = None
            elif reliability is not None:
                self._attempt_reliability = reliability
        return view

    def _coordinate(self, resources: ExitStack) -> None:
        """Each wake handles at most one outcome, one journal batch and one offer."""
        unpublished: DeliveryRequest | None = None
        timeout = None
        while True:
            self._journal_ready.wait(timeout)
            # Clear before checking predicates. A notification after this point
            # remains set for the next pass. Earlier notifications are covered
            # by the current pass and successful backlog progress re-arms it.
            self._journal_ready.clear()
            if self._schedule is not None:
                result = self._scheduled_epoch(self._schedule, resources, unpublished)
                if result is None:
                    return
                unpublished, timeout = result
                continue
            with self._lock:
                stopping = self._stop
                retry, reopen = self._retry, self._reopen
                self._retry = self._reopen = False
            if not stopping and reopen:
                failure = self._reopen_journal(resources)
                if failure is not None:
                    with self._lock:
                        previous = self._workers["coordinator"]
                        if not previous.cleanup_failed:
                            self._workers["coordinator"] = replace(previous, failure="acquisition")
                    return
            self._apply_available()
            with self._lock:
                if self._stop:
                    return

            self._service_journal(retry)
            if unpublished is None:
                unpublished = self._prepare_offer()
            if unpublished is not None and self._publish_request(unpublished):
                unpublished = None

    def _apply_available(self, *, defer_retirement: bool = False) -> bool:
        try:
            outcome = self._outcomes.get_nowait()
        except Empty:
            return False
        self._destination_ready.set()
        before = self._coordinator.state()
        self._coordinator.apply_outcome(outcome, defer_retirement=defer_retirement)
        matched = outcome.attempt_id == before.attempt_id and not before.retirement_pending
        self._publish_view(resolved_attempt=outcome.attempt_id if matched else None)
        return matched

    def _reopen_journal(self, resources: ExitStack) -> JournalFailure | None:
        self._journal = None
        try:
            resources.close()
        except Exception:
            with self._lock:
                self._workers["coordinator"] = replace(
                    self._workers["coordinator"], cleanup_failed=True
                )
            return JournalFailure.STRUCTURAL
        try:
            self._journal = resources.enter_context(self._journal_resource())
        except JournalError as exc:
            return exc.failure
        except Exception:
            return JournalFailure.UNAVAILABLE
        with self._lock:
            # Reopening is resource acquisition, not proof of restored retention or retirement.
            self._progress = replace(self._progress, retained_at=None, retired_at=None)
        return None

    def _scheduled_epoch(
        self,
        schedule: DeliverySchedule,
        resources: ExitStack,
        unpublished: DeliveryRequest | None,
    ) -> tuple[DeliveryRequest | None, float | None] | None:
        """Apply one outcome, then service bounded journal and destination work."""
        with self._lock:
            stopping = self._stop
        before = self._coordinator.state()
        if self._apply_available(defer_retirement=True):
            schedule.applied(before, self._coordinator.state(), self._clock())
        if stopping:
            return None

        epoch_start = self._clock()
        retry_due = schedule.journal.due is None or schedule.journal.due <= epoch_start
        if schedule.reopen_needed and retry_due and not schedule.journal_unsafe:
            failure = self._reopen_journal(resources)
            if failure is None:
                schedule.reopen_needed = False
                schedule.journal_recovered("reopen")
                schedule.important_ready = True
            else:
                schedule.journal_failed("reopen", failure, self._clock())

        view = self._coordinator.state()
        if view.retirement_pending and schedule.eligible("retire", retry_due=retry_due):
            retired = self._coordinator.reconcile_retirement()
            if retired and "stage" not in schedule.blocked:
                schedule.capacity_waiting = False
            view = self._publish_view()
            if view.retirement_failure is not None:
                schedule.journal_failed("retire", view.retirement_failure.category, self._clock())
            else:
                schedule.journal_recovered("retire")

        retained = self._scheduled_retention(schedule, retry_due)
        if unpublished is None:
            unpublished = self._scheduled_selection(schedule, retry_due)
        if unpublished is not None and self._publish_request(unpublished):
            schedule.dispatched(unpublished.records[0].reliability, self._clock())
            unpublished = None

        now = self._clock()
        discarded = 0
        if not schedule.destination_degraded and (schedule.destination.due or 0) > now:
            discarded = self._coordinator.discard_routine()
            if discarded:
                self._publish_view()

        admission = self._admission.snapshot()
        with self._lock:
            self._schedule_view = schedule.state()
            destination_available = not self._workers["destination"].finished
        if (retained and admission.pending > admission.routine_pending) or (
            discarded and admission.routine_pending
        ):
            return unpublished, 0
        deadlines = []
        if (
            schedule.journal.due is not None
            and schedule.journal.due > epoch_start
            and not schedule.journal_unsafe
        ):
            deadlines.append(schedule.journal.due)
        if (
            destination_available
            and not schedule.destination_degraded
            and self._coordinator.state().attempt_id is None
            and (
                admission.routine_pending
                or (schedule.important_ready and schedule.eligible("select", retry_due=True))
            )
        ):
            eligible_at = max(schedule.pacing_until, schedule.destination.due or 0)
            if eligible_at > epoch_start:
                deadlines.append(eligible_at)
        return unpublished, (
            min(TIMEOUT_MAX, max(0, min(deadlines) - self._clock())) if deadlines else None
        )

    def _scheduled_retention(self, schedule: DeliverySchedule, retry_due: bool) -> bool:
        if schedule.capacity_waiting or not schedule.eligible("stage", retry_due=retry_due):
            return False
        coordinator = self._coordinator
        coordinator.acquire_important()
        view = self._publish_view()
        if not view.staged:
            return False
        if "stage" in schedule.retrying:
            coordinator.reconcile_staged()
        coordinator.retain_staged()
        current = self._publish_view()
        if current.counts[Metric.JOURNAL_CONFIRMED] > view.counts[Metric.JOURNAL_CONFIRMED]:
            schedule.important_ready = True
        failure = current.staging_failure
        if failure is None:
            schedule.journal_recovered("stage")
            return not current.staged
        if failure.category == JournalFailure.CAPACITY:
            schedule.journal_recovered("stage")
            schedule.capacity_waiting = True
            try:
                if self._borrow_journal().usage().pending == 0:
                    schedule.journal_failed(
                        "stage", "staging_exceeds_empty_capacity", self._clock()
                    )
            except JournalError as exc:
                schedule.journal_failed("stage", exc.failure, self._clock())
                schedule.capacity_waiting = "stage" in schedule.blocked
        else:
            schedule.journal_failed("stage", failure.category, self._clock())
        return False

    def _scheduled_selection(
        self, schedule: DeliverySchedule, retry_due: bool
    ) -> DeliveryRequest | None:
        with self._lock:
            if self._stop or self._workers["destination"].finished:
                return None
        now = self._clock()
        if (
            schedule.destination_degraded
            or schedule.pacing_until > now
            or (schedule.destination.due or 0) > now
            or self._view.attempt_id is not None
        ):
            return None
        routine_waiting = self._admission.snapshot().routine_pending > 0
        deadline = deadline_after(now, schedule.config.attempt_timeout)
        if (
            schedule.important_ready
            and schedule.eligible("select", retry_due=retry_due)
            and (
                not routine_waiting or schedule.important_streak < schedule.config.important_weight
            )
        ):
            request = self._coordinator.prepare_important(deadline=deadline)
            view = self._publish_view(Reliability.IMPORTANT)
            if view.selection_failure is not None:
                schedule.journal_failed("select", view.selection_failure.category, self._clock())
            else:
                schedule.journal_recovered("select")
                schedule.important_ready = request is not None
                if request is not None:
                    return request
        if routine_waiting:
            request = self._coordinator.prepare_routine(deadline=deadline)
            self._publish_view(Reliability.ROUTINE)
            return request
        return None

    def _service_journal(self, retry: bool) -> None:
        coordinator = self._coordinator
        if retry:
            coordinator.reconcile_retirement()
            coordinator.reconcile_staged()
        acquired = coordinator.acquire_important()
        self._publish_view()
        if retry or acquired:
            coordinator.retain_staged()
            view = self._publish_view()
            if not view.staged:
                pending = self._admission.snapshot()
                if pending.pending > pending.routine_pending:
                    self._journal_ready.set()

    def _prepare_offer(self) -> DeliveryRequest | None:
        with self._lock:
            offer = self._offer
            if self._stop or offer is None:
                return None
            if self._workers["destination"].finished:
                self._offer = None
                return None
        # The offer stays reserved across I/O so no caller can authorize a
        # second selection before the owner has published its attempt state.
        if offer.reliability is Reliability.IMPORTANT:
            request = self._coordinator.prepare_important(
                deadline=offer.deadline, after=offer.after
            )
        else:
            request = self._coordinator.prepare_routine(deadline=offer.deadline)
        self._publish_view(offer.reliability)
        with self._lock:
            self._offer = None
        return request

    def _publish_request(self, request: DeliveryRequest) -> bool:
        with self._lock:
            if self._stop or self._workers["destination"].finished:
                return False
            try:
                self._requests.put_nowait(request)
            except Full:
                self._request_blocked = True
                self._request_failures += 1
                return False
            self._request_blocked = False
        self._destination_ready.set()
        return True

    def _execute(self, executor: DestinationExecutor) -> None:
        """Use only destination I/O and mailbox/control state in this context."""
        while True:
            self._destination_ready.wait()
            self._destination_ready.clear()
            if self._unpublished_outcome is None:
                with self._lock:
                    if self._stop:
                        return
                    try:
                        request = self._requests.get_nowait()
                    except Empty:
                        continue
                self._journal_ready.set()
                started_at = self._observation_time()
                with self._lock:
                    self._executing_attempt = (request.attempt_id, started_at)
                outcome = executor.execute(request)
                # This owner knows the call returned for this request. A wrong
                # adapter identity is malformed completion, never proof for
                # another attempt. Stale mailbox messages still go to L-C1.
                if outcome.attempt_id != request.attempt_id:
                    outcome = DeliveryOutcome(
                        request.attempt_id, failure=ExecutionFailure.MALFORMED
                    )
                self._unpublished_outcome = outcome

            try:
                self._outcomes.put_nowait(self._unpublished_outcome)
            except Full:
                with self._lock:
                    self._outcome_blocked = True
                    self._outcome_failures += 1
            else:
                self._unpublished_outcome = None
                with self._lock:
                    self._outcome_blocked = False
            self._journal_ready.set()
            with self._lock:
                if self._stop:
                    return
