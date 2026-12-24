"""Architect-owned Group D behavioural scenarios executed under the supervisor."""

import io
import json
import random
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from threading import Barrier
from typing import TypeVar
from uuid import UUID

import pytest
from test_support.scope import atomic_json, remember_failure, set_stage
from test_support.watchdogs import Watchdogs

from telemetryhub.blob_storage import (
    BlobConflictError,
    BlobIntegrityError,
    BlobNotFoundError,
    BlobStorageService,
    BlobUnavailableError,
)
from telemetryhub.operational_logging import Severity, SubmissionOutcome

from .concurrency_model import Object
from .concurrency_scenarios import configured, graceful_stop
from .fault_backend import create_fault_adapter
from .fault_contract import Corruption, FaultEvidence
from .fault_diagnostics import DiagnosticLogger
from .fault_model import RecoveryModel
from .fault_process import crash, wait_marker, writer
from .fault_streams import CANARY, FailingInput, FailingOutput, StreamFailure
from .harness import RecordingLogger
from .persistence_contract import CrashKind, PersistenceAdapter, StartupRejected, StorageBinding
from .persistence_harness import (
    Acknowledged,
    Upload,
    check_metadata,
    collect_acknowledged,
    decode_receipt,
    representative_uploads,
    submit,
    verify_content,
    verify_metadata,
    verify_recovered,
)
from .persistence_process import verify_in_process, write_in_process

T = TypeVar("T")
DATA = bytes(range(256)) * 17
PAYLOAD_CANARY = "synthetic-sensitive-payload-4e20"


@contextmanager
def guarded(context: AbstractContextManager[T]) -> Iterator[T]:
    """Record an escaping assertion before contributor cleanup can suppress it."""
    failure: BaseException | None = None
    with context as value:
        try:
            yield value
        except BaseException as exc:
            failure = exc
            remember_failure(exc)
            raise
    if failure is not None:
        raise failure


@contextmanager
def opened(
    adapter: PersistenceAdapter, binding: StorageBinding, logger: RecordingLogger | None = None
) -> Iterator[BlobStorageService]:
    set_stage("reopening")
    with guarded(
        adapter.reopen(binding, logger if logger is not None else RecordingLogger())
    ) as service:
        set_stage("operations")
        yield service
        set_stage("service-cleanup")


def prepopulate(service: BlobStorageService) -> list[Acknowledged]:
    return collect_acknowledged(service, [Upload("prior-a", b"prior"), Upload("prior-b", DATA)])


def assert_stream_cause(error: BaseException) -> None:
    current: BaseException | None = error
    seen = set()
    while current is not None and id(current) not in seen:
        if isinstance(current, StreamFailure):
            return
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    raise AssertionError("Underlying stream failure was lost")


def input_failure(service: BlobStorageService, upload: Upload, position: int) -> None:
    source = FailingInput(upload.data, position)
    with pytest.raises((StreamFailure, BlobUnavailableError)) as raised:
        service.store(source, idempotency_key=upload.key)
    assert_stream_cause(raised.value)
    assert source.failed and not source.closed


def output_failure(service: BlobStorageService, item: Acknowledged) -> None:
    destination = FailingOutput(7)
    with pytest.raises((StreamFailure, BlobUnavailableError)) as raised:
        service.retrieve(item.receipt.blob_id, destination)
    assert_stream_cause(raised.value)
    assert destination.failed and not destination.closed
    assert destination.getvalue() == item.upload.data[:7]


def stream_case(directory: Path, position: int) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        with opened(adapter, binding) as service:
            prior = prepopulate(service)
            upload = Upload("failed-input", DATA)
            input_failure(service, upload, position)
            verify_recovered(service, prior)
        graceful_stop(adapter, binding)
        with opened(adapter, binding) as service:
            item = submit(service, upload)
            verify_recovered(service, [*prior, item])


def d01(directory: Path) -> None:
    stream_case(directory, 0)


def d02(directory: Path, position: int) -> None:
    stream_case(directory, position)


def d03(directory: Path) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        with opened(adapter, bindings["experiment"]) as service:
            prior = prepopulate(service)
            output_failure(service, prior[1])
            verify_recovered(service, prior)


def uncertain_write(
    adapter: PersistenceAdapter,
    binding: StorageBinding,
    upload: Upload,
    directory: Path,
    *,
    incomplete: bool = False,
    lost_ack: bool = False,
) -> Acknowledged | None:
    mode = "incomplete" if incomplete else "eof"
    boundary = adapter.crash_boundary(binding) if not lost_ack else None
    with writer(binding, upload, directory, mode) as process:
        marker = wait_marker(process, directory / "boundary.json")
        assert marker == {"consumed": 1 if incomplete else len(upload.data), "eof": not incomplete}
        if lost_ack:
            # The independent controller observes the generated receipt but
            # does not deliver it to the logical external caller.
            frame = wait_marker(process, directory / "outcome.json")
            receipt = decode_receipt(frame["receipt"])
            check_metadata(receipt, upload)
            process.kill()
            process.wait(timeout=Watchdogs.from_environment().cleanup)
            return Acknowledged(upload, receipt)
        assert boundary is not None
        crash(adapter, binding, process, boundary)
        path = directory / "outcome.json"
        if path.exists():
            frame = json.loads(path.read_text())
            if "receipt" in frame:
                assert not incomplete, "Incomplete input was acknowledged"
                receipt = decode_receipt(frame["receipt"])
                check_metadata(receipt, upload)
                return Acknowledged(upload, receipt)
            assert frame == {"unavailable": True}
        return None


def resolve(
    service: BlobStorageService,
    model: RecoveryModel,
    upload: Upload,
    observed: Acknowledged | None,
) -> Acknowledged:
    result = submit(service, upload)
    if observed is not None:
        assert result == observed
    model.acknowledge(upload.key, upload.data, result.receipt)
    verify_recovered(service, [result])
    return result


def interruption_case(directory: Path, mode: str) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        with opened(adapter, binding) as service:
            prior = prepopulate(service)
        upload = Upload("interrupted", DATA)
        model = RecoveryModel(binding.expected_namespace)
        for item in prior:
            model.acknowledge(item.upload.key, item.upload.data, item.receipt)
        observed = uncertain_write(
            adapter,
            binding,
            upload,
            directory / "writer",
            incomplete=mode == "incomplete",
            lost_ack=mode in ("lost_ack", "known-conflict"),
        )
        if observed:
            model.acknowledge(upload.key, upload.data, observed.receipt)
        else:
            model.interrupted(upload.key, upload.data, incomplete=mode == "incomplete")
        with opened(adapter, binding) as service:
            if mode in ("conflict", "known-conflict"):
                competitor = Upload(upload.key, upload.data + b"different")
                try:
                    winner = submit(service, competitor)
                except BlobConflictError:
                    winner = submit(service, upload)
                    model.resolve_conflict(upload.key, competitor.data, upload.data, winner.receipt)
                    if observed:
                        assert winner == observed
                else:
                    assert observed is None, "Known commitment overwritten"
                    model.acknowledge(competitor.key, competitor.data, winner.receipt)
                verify_recovered(service, [*prior, winner])
            else:
                result = resolve(service, model, upload, observed)
                verify_recovered(service, [*prior, result])


def d04(directory: Path) -> None:
    interruption_case(directory, "uncertain")


def d05(directory: Path) -> None:
    interruption_case(directory, "incomplete")


def d06(directory: Path) -> None:
    interruption_case(directory, "lost_ack")


def d07(directory: Path, known: bool) -> None:
    interruption_case(directory, "known-conflict" if known else "conflict")


def d08(directory: Path, kind: str) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        uploads = {item.key: item for item in representative_uploads()}
        chosen = {
            "empty": uploads["empty"],
            "single": uploads["single"],
            "compressible": uploads["compressible"],
            "bmp": uploads["bmp"],
            "multichunk": Upload("multichunk", random.Random(8).randbytes(65_539), 1021),
            "large": Upload("large", random.Random(80).randbytes(2 * 1024 * 1024), 4093),
            "image": uploads["png"],
            "deduplicable": uploads["same-bytes-other-key"],
        }[kind]
        prior = []
        if kind == "deduplicable":
            with opened(adapter, binding) as service:
                prior = [submit(service, uploads["binary"])]
        boundary = adapter.crash_boundary(binding)
        assert boundary.description.strip()
        set_stage("individual-ack-crash", kind=kind, boundary=boundary.description)

        def interrupt() -> None:
            if boundary.kind is CrashKind.EXTERNAL_STORAGE_SERVICE:
                adapter.crash_external_storage(binding)
            else:
                assert boundary.kind is CrashKind.WORKER_PROCESS

        acknowledged, _ = write_in_process(binding, [chosen], directory, crash=interrupt)
        verify_in_process(binding, [*prior, *acknowledged], directory)


def d09(directory: Path) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        with opened(adapter, binding) as service:
            prior = prepopulate(service)
            input_failure(service, Upload("failed", DATA), 31)
        uncertain_write(
            adapter, binding, Upload("incomplete", DATA), directory / "writer", incomplete=True
        )
        with opened(adapter, binding) as service:
            verify_recovered(service, prior)


def integrity_result(service: BlobStorageService, item: Acknowledged) -> bool:
    destination = io.BytesIO()
    try:
        service.retrieve(item.receipt.blob_id, destination)
    except BlobIntegrityError:
        assert not destination.closed
        return False
    else:
        # Transparent exact repair is expressly permitted by D-D8.
        assert destination.getvalue() == item.upload.data, "Corrupt payload returned successfully"
        verify_metadata(service, item)
        return True


def assert_event(
    logger: RecordingLogger, name: str, binding: StorageBinding, item: Acknowledged | None = None
) -> None:
    matching = [event for event in logger.events if event.event == f"blob_storage.{name}"]
    assert matching, f"Missing diagnostic {name}"
    for event in matching:
        assert event.severity >= Severity.ERROR and event.component == "blob_storage"
        assert event.message and CANARY not in event.message
        assert PAYLOAD_CANARY not in event.message
        context = event.context or {}
        assert CANARY not in repr(context) and PAYLOAD_CANARY not in repr(context)
        if isinstance(logger, DiagnosticLogger):
            assert CANARY not in repr(logger.details) and PAYLOAD_CANARY not in repr(logger.details)
        assert context.get("namespace") == binding.expected_namespace
        if item is not None:
            assert context.get("blob_id") == str(item.receipt.blob_id)


def retain_fault(
    directory: Path, evidence: FaultEvidence, binding: StorageBinding, blob_id: UUID | None
) -> None:
    assert evidence.namespace == binding.expected_namespace and evidence.blob_id == blob_id
    assert evidence.boundary.strip() and evidence.before.strip() and evidence.after.strip()
    assert evidence.before != evidence.after, "Fault adapter did not observe a change"
    atomic_json(
        directory / "fault-evidence.json",
        {
            "namespace": evidence.namespace,
            "blob_id": str(blob_id) if blob_id else None,
            "boundary": evidence.boundary,
            "before": evidence.before,
            "after": evidence.after,
        },
    )


def corruption_case(
    directory: Path,
    fault: Corruption,
    *,
    replay: bool = False,
    delivery: SubmissionOutcome = SubmissionOutcome.ACCEPTED,
) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        logger = DiagnosticLogger(delivery)
        with opened(adapter, binding, logger) as service:
            item, unrelated = prepopulate(service)
            set_stage("fault-injection", fault=fault.value)
            with guarded(
                create_fault_adapter().corrupt(binding, item.receipt.blob_id, fault)
            ) as evidence:
                retain_fault(directory, evidence, binding, item.receipt.blob_id)
                if replay or fault is Corruption.ASSOCIATION:
                    try:
                        result = submit(service, item.upload)
                    except BlobIntegrityError:
                        assert_event(logger, "integrity_failure", binding, item)
                    else:
                        assert result == item
                        verify_content(service, item)
                        verify_metadata(service, item)
                elif fault is Corruption.IDENTITY:
                    try:
                        inspected = service.inspect(item.receipt.blob_id)
                    except BlobIntegrityError:
                        assert_event(logger, "integrity_failure", binding, item)
                    else:
                        assert inspected == item.receipt
                        verify_content(service, item)
                else:
                    if not integrity_result(service, item):
                        assert_event(logger, "integrity_failure", binding, item)
                # A failed observed access cannot hide deletion of the known
                # identity. Recheck while the fault is still active.
                if fault in (Corruption.TRUNCATE, Corruption.MODIFY, Corruption.MISSING_PAYLOAD):
                    try:
                        inspected = service.inspect(item.receipt.blob_id)
                    except BlobIntegrityError:
                        pass
                    else:
                        assert inspected == item.receipt
                    integrity_result(service, item)
                verify_recovered(service, [unrelated])


def d10(directory: Path) -> None:
    corruption_case(directory, Corruption.TRUNCATE)


def d11(directory: Path) -> None:
    corruption_case(directory, Corruption.MODIFY)


def d12(directory: Path) -> None:
    corruption_case(directory, Corruption.MISSING_PAYLOAD)


def d13(directory: Path, fault: str) -> None:
    corruption_case(directory, Corruption(fault))


def d14(directory: Path, delivery: str) -> None:
    corruption_case(directory, Corruption.MODIFY, replay=True, delivery=SubmissionOutcome(delivery))


def d15(directory: Path, delivery: str) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        logger = DiagnosticLogger(SubmissionOutcome(delivery))
        with opened(adapter, binding, logger) as service:
            prior = prepopulate(service)
            set_stage("fault-injection", fault="unavailable")
            with guarded(adapter.unavailable(binding.target)):
                for action, item in (
                    (lambda: service.store(io.BytesIO(DATA), idempotency_key="unavailable"), None),
                    (lambda: service.retrieve(prior[0].receipt.blob_id, io.BytesIO()), prior[0]),
                    (lambda: service.inspect(prior[0].receipt.blob_id), prior[0]),
                ):
                    logger.events.clear()
                    logger.details.clear()
                    with pytest.raises(BlobUnavailableError):
                        action()
                    assert_event(logger, "backend_unavailable", binding, item)
        with opened(adapter, binding) as service:
            verify_recovered(service, prior)
            submit(service, Upload("unavailable", DATA))


def d16(directory: Path) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        with opened(adapter, binding) as service:
            prior = prepopulate(service)
        upload = Upload("network-interrupted", DATA)
        with writer(binding, upload, directory / "writer", "incomplete") as process:
            marker = wait_marker(process, directory / "writer" / "boundary.json")
            assert marker == {"consumed": 1, "eof": False}
            set_stage("fault-injection", fault="disconnect")
            with guarded(create_fault_adapter().disconnect(binding)) as interruption:
                retain_fault(directory, interruption.evidence, binding, None)
                (directory / "writer" / "continue").touch()
                interruption.wait_until_affected()
            # A valid implementation may wait for connectivity restoration.
            # Do not impose a production outage-response deadline.
            frame = wait_marker(process, directory / "writer" / "outcome.json")
            observed = None
            if "receipt" in frame:
                receipt = decode_receipt(frame["receipt"])
                check_metadata(receipt, upload)
                observed = Acknowledged(upload, receipt)
            else:
                assert frame == {"unavailable": True}
            process.kill()
            process.wait(timeout=Watchdogs.from_environment().cleanup)
        with opened(adapter, binding) as service:
            model = RecoveryModel(binding.expected_namespace)
            model.interrupted(upload.key, upload.data)
            result = resolve(service, model, upload, observed)
            verify_recovered(service, [*prior, result])


def d17(directory: Path) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        with opened(adapter, binding) as service:
            prior = prepopulate(service)
            gate = Barrier(4)
            watchdogs = Watchdogs.from_environment()

            def fail() -> None:
                gate.wait(watchdogs.barrier)
                input_failure(service, Upload("race", DATA), 1023)

            def valid(upload: Upload) -> Acknowledged:
                gate.wait(watchdogs.barrier)
                return submit(service, upload)

            def conflict() -> None:
                gate.wait(watchdogs.barrier)
                with pytest.raises(BlobConflictError):
                    submit(service, Upload(prior[0].upload.key, b"competing value"))

            with ThreadPoolExecutor(max_workers=4) as pool:
                rejected = pool.submit(conflict)
                failed = pool.submit(fail)
                first = pool.submit(valid, Upload("independent", b"valid"))
                second = pool.submit(valid, Upload("race", DATA))
                failed.result(timeout=watchdogs.local)
                rejected.result(timeout=watchdogs.local)
                acknowledged = [
                    first.result(timeout=watchdogs.local),
                    second.result(timeout=watchdogs.local),
                ]
        graceful_stop(adapter, binding)
        with opened(adapter, binding) as service:
            model = RecoveryModel(binding.expected_namespace)
            for item in [*prior, *acknowledged]:
                model.acknowledge(item.upload.key, item.upload.data, item.receipt)
            verify_recovered(service, [*prior, *acknowledged])
            recovered = []
            for item in [*prior, *acknowledged]:
                destination = io.BytesIO()
                service.retrieve(item.receipt.blob_id, destination)
                recovered.append(
                    Object(
                        binding.expected_namespace,
                        item.upload.key,
                        destination.getvalue(),
                        service.inspect(item.receipt.blob_id),
                    )
                )
            model.require_complete(recovered)


def d18(directory: Path) -> None:
    with configured(directory / "resource", ("alpha", "beta")) as (adapter, bindings):
        a, b = bindings["alpha"], bindings["beta"]
        with opened(adapter, a) as first, opened(adapter, b) as second:
            damaged = submit(first, Upload("same-key", DATA))
            unaffected = submit(second, Upload("same-key", b"isolated"))
            set_stage("fault-injection", fault="namespace-targeted")
            with guarded(
                create_fault_adapter().corrupt(a, damaged.receipt.blob_id, Corruption.MODIFY)
            ) as evidence:
                retain_fault(directory, evidence, a, damaged.receipt.blob_id)
                integrity_result(first, damaged)
                try:
                    verify_recovered(second, [unaffected])
                    with pytest.raises(BlobNotFoundError):
                        second.retrieve(damaged.receipt.blob_id, io.BytesIO())
                except BlobUnavailableError:
                    # A shared physical boundary may temporarily be unavailable.
                    pass
        with opened(adapter, b) as service:
            verify_recovered(service, [unaffected])
            with pytest.raises(BlobNotFoundError):
                service.retrieve(damaged.receipt.blob_id, io.BytesIO())


def d19(directory: Path, delivery: str) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        logger = DiagnosticLogger(SubmissionOutcome(delivery))
        with opened(adapter, binding, logger) as service:
            secret_data = PAYLOAD_CANARY.encode() + DATA
            prior = collect_acknowledged(
                service, [Upload("prior", b"prior"), Upload("sensitive", secret_data)]
            )
            input_failure(service, Upload("input-failed", secret_data), 3)
            assert_event(logger, "input_stream_failure", binding)
            output_failure(service, prior[1])
            assert_event(logger, "output_stream_failure", binding, prior[1])
            empty = submit(service, Upload("empty-diagnostic", b""))
            verify_recovered(service, [*prior, empty])
        set_stage("fault-injection", fault="unavailable-startup")
        with guarded(adapter.unavailable(binding.target)):
            with pytest.raises(StartupRejected):
                with opened(adapter, binding, logger):
                    raise AssertionError("Unavailable startup succeeded")
        assert_event(logger, "recovery_failure", binding)


def d20(directory: Path, seed: int) -> None:
    rng = random.Random(seed)
    trace: list[str] = []
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        model = RecoveryModel(binding.expected_namespace)
        acknowledged: list[Acknowledged] = []
        try:
            actions = ["input", "interrupt", "store"] * 2
            rng.shuffle(actions)
            for index, action in enumerate(actions):
                data = rng.randbytes(rng.randrange(32, 2048))
                upload = Upload(f"seed-{seed}-{index}", data)
                trace.append(f"{index}:{action}:{upload.key}:{len(data)}")
                observed = None
                if action == "interrupt":
                    observed = uncertain_write(
                        adapter, binding, upload, directory / f"writer-{index}"
                    )
                    model.interrupted(upload.key, data)
                with opened(adapter, binding) as service:
                    if action == "input":
                        position = rng.randrange(len(data))
                        trace.append(f"input fault position={position}")
                        input_failure(service, upload, position)
                        model.interrupted(upload.key, data, incomplete=True)
                    result = resolve(service, model, upload, observed)
                    acknowledged.append(result)
                    output_failure(service, result)
                    verify_recovered(service, acknowledged)
                    for item, expected in zip(acknowledged, model.committed, strict=True):
                        dest = io.BytesIO()
                        service.retrieve(item.receipt.blob_id, dest)
                        model.observe(
                            expected, dest.getvalue(), service.inspect(item.receipt.blob_id)
                        )
                graceful_stop(adapter, binding)
            with opened(adapter, binding) as service:
                recovered = []
                for item in acknowledged:
                    destination = io.BytesIO()
                    service.retrieve(item.receipt.blob_id, destination)
                    recovered.append(
                        Object(
                            binding.expected_namespace,
                            item.upload.key,
                            destination.getvalue(),
                            service.inspect(item.receipt.blob_id),
                        )
                    )
                model.require_complete(recovered)
        except BaseException as exc:
            exc.add_note(f"seed={seed}; trace={trace}")
            raise
