"""Architect-owned Group B integration acceptance cases.

Container replacement (B04), host reboot (B16) and physical power loss (B17)
have separate deployment qualification procedures.
"""

import io
import random
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

import pytest

from telemetryhub.blob_storage import BlobNotFoundError, BlobStorageService

from .harness import RecordingLogger
from .persistence_contract import (
    CrashKind,
    PersistenceAdapter,
    ResourceFactory,
    StartupRejected,
    StorageBinding,
    StorageTarget,
)
from .persistence_harness import (
    Acknowledged,
    Upload,
    check_distinct,
    collect_acknowledged,
    representative_uploads,
    submit,
    verify_conflict,
    verify_content,
    verify_metadata,
    verify_recovered,
    verify_replay,
)
from .persistence_pending import pending_persistence
from .persistence_process import verify_in_process, write_in_process

pytestmark = pending_persistence


def populate(
    adapter: PersistenceAdapter, target: StorageTarget, uploads: Sequence[Upload]
) -> tuple[StorageBinding, list[Acknowledged]]:
    with adapter.provision(target, RecordingLogger()) as provisioned:
        assert isinstance(provisioned.identity, str) and provisioned.identity
        binding = StorageBinding(target, provisioned.identity, target.namespace)
        acknowledged = collect_acknowledged(provisioned.service, uploads)
    adapter.graceful_stop(binding)
    return binding, acknowledged


def assert_missing(service: BlobStorageService, item: Acknowledged) -> None:
    with io.BytesIO() as destination, pytest.raises(BlobNotFoundError):
        service.retrieve(item.receipt.blob_id, destination)
    with pytest.raises(BlobNotFoundError):
        service.inspect(item.receipt.blob_id)


def assert_rejected(adapter: PersistenceAdapter, binding: StorageBinding) -> None:
    entered = False
    with pytest.raises(StartupRejected), adapter.reopen(binding, RecordingLogger()):
        entered = True
    assert not entered, "Rejected startup exposed a usable service before failure"


def test_b01_graceful_restart(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        target = StorageTarget(resource, "graceful")
        uploads = [
            upload
            for upload in representative_uploads()
            if upload.key in {"empty", "binary", "png", "bmp"}
        ]
        binding, acknowledged = populate(persistence_adapter, target, uploads)
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            verify_recovered(service, acknowledged)


def test_b02_independent_process_recreation(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory, tmp_path: Path
) -> None:
    with resource_factory() as resource:
        binding, _ = populate(persistence_adapter, StorageTarget(resource, "process"), [])
        # The initial provision has closed. Both writer and verifier are new
        # interpreter processes; the parent retains the original data and receipts.
        acknowledged, pid = write_in_process(binding, representative_uploads(), tmp_path)
        print(f"B02 writer PID {pid} exited normally; starting fresh verifier process")
        persistence_adapter.graceful_stop(binding)
        verify_in_process(binding, acknowledged, tmp_path)


def test_b03_abrupt_process_termination(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory, tmp_path: Path
) -> None:
    with resource_factory() as resource:
        binding, _ = populate(persistence_adapter, StorageTarget(resource, "crash"), [])
        boundary = persistence_adapter.crash_boundary(binding)
        assert boundary.description.strip()
        print(f"B03 persistence boundary: {boundary.kind.value}; {boundary.description}")
        if boundary.kind is CrashKind.EXTERNAL_STORAGE_SERVICE:

            def crash() -> None:
                persistence_adapter.crash_external_storage(binding)
        else:
            assert boundary.kind is CrashKind.WORKER_PROCESS

            def crash() -> None:
                # The parent kills the worker itself. No graceful shutdown command.
                pass

        acknowledged, pid = write_in_process(
            binding, representative_uploads(), tmp_path, crash=crash
        )
        print(f"B03 writer PID {pid} killed with SIGKILL; reopening same configured storage")
        verify_in_process(binding, acknowledged, tmp_path)


def test_b05_stable_blob_identifiers(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        binding, acknowledged = populate(
            persistence_adapter,
            StorageTarget(resource, "identity"),
            [Upload("first", b"equal"), Upload("second", b"equal")],
        )
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            for item in acknowledged:
                assert service.inspect(item.receipt.blob_id).blob_id == item.receipt.blob_id
                verify_replay(service, item)
            check_distinct(acknowledged)


def test_b06_bitwise_recovery_integrity(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        binding, acknowledged = populate(
            persistence_adapter, StorageTarget(resource, "bytes"), representative_uploads()
        )
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            for item in acknowledged:
                verify_content(service, item)


def test_b07_metadata_recovery_integrity(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        binding, acknowledged = populate(
            persistence_adapter, StorageTarget(resource, "metadata"), representative_uploads()
        )
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            for item in acknowledged:
                verify_metadata(service, item)


def test_b08_idempotent_replay_after_recovery(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        binding, acknowledged = populate(
            persistence_adapter,
            StorageTarget(resource, "replay"),
            [Upload("empty", b""), Upload("request", b"\x00binary")],
        )
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            for item in acknowledged:
                verify_replay(service, item)


def test_b09_idempotency_conflict_after_recovery(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        binding, acknowledged = populate(
            persistence_adapter,
            StorageTarget(resource, "conflict"),
            [Upload("empty", b""), Upload("request", b"original")],
        )
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            for item in acknowledged:
                verify_conflict(service, item)
                verify_replay(service, item)


def test_b10_namespace_isolation(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        a_binding, a_items = populate(
            persistence_adapter,
            StorageTarget(resource, "experiment-a"),
            [Upload("shared-key", b"alpha")],
        )
        b_binding, b_items = populate(
            persistence_adapter,
            StorageTarget(resource, "application-b"),
            [Upload("shared-key", b"beta")],
        )
        a_item, b_item = a_items[0], b_items[0]
        assert a_item.receipt.blob_id != b_item.receipt.blob_id
        with (
            persistence_adapter.reopen(a_binding, RecordingLogger()) as a,
            persistence_adapter.reopen(b_binding, RecordingLogger()) as b,
        ):
            verify_recovered(a, a_items)
            verify_recovered(b, b_items)
            assert_missing(a, b_item)
            assert_missing(b, a_item)
            added = submit(a, Upload("added-in-a", b"new observation"))
            assert_missing(b, added)
            verify_recovered(b, b_items)
        persistence_adapter.graceful_stop(a_binding)
        persistence_adapter.graceful_stop(b_binding)
        with (
            persistence_adapter.reopen(a_binding, RecordingLogger()) as a,
            persistence_adapter.reopen(b_binding, RecordingLogger()) as b,
        ):
            verify_recovered(a, [a_item, added])
            verify_recovered(b, b_items)
            assert_missing(a, b_item)
            assert_missing(b, a_item)
            assert_missing(b, added)


def test_b11_repeated_recovery(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        binding, acknowledged = populate(
            persistence_adapter, StorageTarget(resource, "cycles"), [Upload("initial", b"first")]
        )
        for cycle in range(4):
            with persistence_adapter.reopen(binding, RecordingLogger()) as service:
                verify_recovered(service, acknowledged)
                acknowledged.append(
                    submit(service, Upload(f"cycle-{cycle}", b"identical new data"))
                )
                check_distinct(acknowledged)
            persistence_adapter.graceful_stop(binding)
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            verify_recovered(service, acknowledged)


@pytest.mark.parametrize("seed", [20261222, 60217])
def test_b12_seeded_model_based_persistence(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory, seed: int
) -> None:
    rng = random.Random(seed)
    model: dict[str, Acknowledged] = {}
    trace: list[str] = []
    operations = [
        "store",
        "retrieve",
        "inspect",
        "replay",
        "conflict",
        "restart",
        "store",
        "restart",
    ]
    operations += [rng.choice(operations) for _ in range(36)]
    try:
        with resource_factory() as resource, ExitStack() as lifecycle:
            target = StorageTarget(resource, "model")
            trace.append(f"provision namespace={target.namespace}")
            provisioned = lifecycle.enter_context(
                persistence_adapter.provision(target, RecordingLogger())
            )
            assert provisioned.identity
            binding = StorageBinding(target, provisioned.identity, target.namespace)
            service = provisioned.service
            for index, operation in enumerate(operations):
                if operation == "store":
                    key = f"model-{index}"
                    data = rng.randbytes(rng.choice([0, 1, 17, 256, 4097]))
                    trace.append(f"{index}: store key={key} length={len(data)}")
                    item = submit(service, Upload(key, data))
                    model[key] = item
                    trace.append(
                        f"  receipt id={item.receipt.blob_id} sha256={item.receipt.sha256}"
                    )
                    check_distinct(list(model.values()))
                elif operation == "restart":
                    trace.append(f"{index}: restart; verify {len(model)} acknowledged requests")
                    lifecycle.close()
                    persistence_adapter.graceful_stop(binding)
                    service = lifecycle.enter_context(
                        persistence_adapter.reopen(binding, RecordingLogger())
                    )
                    verify_recovered(service, list(model.values()))
                else:
                    key = rng.choice(list(model))
                    item = model[key]
                    trace.append(f"{index}: {operation} key={key} id={item.receipt.blob_id}")
                    if operation == "retrieve":
                        verify_content(service, item)
                    elif operation == "inspect":
                        verify_metadata(service, item)
                    elif operation == "replay":
                        verify_replay(service, item)
                    elif operation == "conflict":
                        verify_conflict(service, item)
            trace.append("final restart and full model validation")
            lifecycle.close()
            persistence_adapter.graceful_stop(binding)
            service = lifecycle.enter_context(
                persistence_adapter.reopen(binding, RecordingLogger())
            )
            verify_recovered(service, list(model.values()))
    except (Exception, pytest.fail.Exception) as exc:
        exc.add_note(f"Group B persistence seed={seed}\n" + "\n".join(trace))
        raise


def test_b13_reopen_intended_storage(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        binding, acknowledged = populate(
            persistence_adapter,
            StorageTarget(resource, "intended"),
            [Upload("known", b"persistent")],
        )
        # Retained from provisioning, not read from the resource being reopened.
        intended = StorageBinding(
            StorageTarget(resource, "intended"), binding.expected_identity, "intended"
        )
        with persistence_adapter.reopen(intended, RecordingLogger()) as service:
            verify_recovered(service, acknowledged)


@pytest.mark.parametrize("mismatch", ["identity", "namespace"])
def test_b14_reject_wrong_binding(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory, mismatch: str
) -> None:
    with resource_factory() as resource_a, resource_factory() as resource_b:
        target_a = StorageTarget(resource_a, "intended")
        target_b = (
            StorageTarget(resource_b, "intended")
            if mismatch == "identity"
            else StorageTarget(resource_a, "other")
        )
        binding_a, items_a = populate(
            persistence_adapter, target_a, [Upload("shared", b"intended bytes")]
        )
        binding_b, items_b = populate(
            persistence_adapter, target_b, [Upload("shared", b"other bytes")]
        )
        if mismatch == "identity":
            assert binding_a.expected_identity != binding_b.expected_identity
        assert_rejected(persistence_adapter, replace(binding_a, target=target_b))
        # Verify both resources after the rejected startup, including idempotency.
        with persistence_adapter.reopen(binding_a, RecordingLogger()) as service:
            verify_recovered(service, items_a)
            assert_missing(service, items_b[0])
        with persistence_adapter.reopen(binding_b, RecordingLogger()) as service:
            verify_recovered(service, items_b)
            assert_missing(service, items_a[0])


def test_b15_reject_unavailable_resource(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as resource:
        binding, acknowledged = populate(
            persistence_adapter,
            StorageTarget(resource, "unavailable"),
            [Upload("known", b"original")],
        )
        with persistence_adapter.unavailable(binding.target):
            assert_rejected(persistence_adapter, binding)
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            verify_recovered(service, acknowledged)


def test_b15_reject_uninitialized_resource(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as existing, resource_factory() as uninitialized:
        binding, acknowledged = populate(
            persistence_adapter, StorageTarget(existing, "existing"), [Upload("known", b"original")]
        )
        target = StorageTarget(uninitialized, "existing")
        assert not persistence_adapter.is_provisioned(target)
        assert_rejected(persistence_adapter, replace(binding, target=target))
        assert not persistence_adapter.is_provisioned(target)
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            verify_recovered(service, acknowledged)


def test_b18_explicit_provisioning(
    persistence_adapter: PersistenceAdapter, resource_factory: ResourceFactory
) -> None:
    with resource_factory() as existing, resource_factory() as uninitialized:
        reference, reference_items = populate(
            persistence_adapter, StorageTarget(existing, "namespace"), [Upload("known", b"other")]
        )
        target = StorageTarget(uninitialized, "namespace")
        assert not persistence_adapter.is_provisioned(target)
        assert_rejected(persistence_adapter, replace(reference, target=target))
        assert not persistence_adapter.is_provisioned(target)

        binding, acknowledged = populate(persistence_adapter, target, [Upload("known", b"new")])
        assert persistence_adapter.is_provisioned(target)
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            verify_recovered(service, acknowledged)

        # Reprovision may be explicitly rejected or safely reopen the same data.
        # Neither outcome may destroy or reassign acknowledged objects.
        reprovision = None
        try:
            with persistence_adapter.provision(target, RecordingLogger()) as provisioned:
                reprovision = provisioned.identity
                assert reprovision == binding.expected_identity
                verify_recovered(provisioned.service, acknowledged)
        except StartupRejected:
            assert reprovision is None
        with persistence_adapter.reopen(binding, RecordingLogger()) as service:
            verify_recovered(service, acknowledged)
        with persistence_adapter.reopen(reference, RecordingLogger()) as service:
            verify_recovered(service, reference_items)
