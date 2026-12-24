"""Shared controller-side assertions for real local and networked workers."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from test_support.scope import remember_failure, set_stage

from .backend import create_persistence_adapter
from .concurrency_controller import WorkerPool, local_specs
from .concurrency_model import (
    Object,
    Observation,
    Operation,
    Outcome,
    Verdict,
    check_history,
    committed_objects,
)
from .harness import RecordingLogger
from .persistence_contract import PersistenceAdapter, StorageBinding, StorageTarget


@contextmanager
def configured(
    directory: Path, namespaces: Sequence[str] = ("experiment",)
) -> Iterator[tuple[PersistenceAdapter, dict[str, StorageBinding]]]:
    set_stage("resource-acquisition", directory=str(directory))
    adapter = create_persistence_adapter()
    directory.mkdir(parents=True, exist_ok=True)
    failure: BaseException | None = None
    with adapter.resource(directory) as resource:
        try:
            bindings = {}
            for namespace in namespaces:
                target = StorageTarget(resource, namespace)
                set_stage("provisioning", resource=resource, namespace=namespace)
                with adapter.provision(target, RecordingLogger()) as provisioned:
                    assert provisioned.identity
                    bindings[namespace] = StorageBinding(target, provisioned.identity, namespace)
                    set_stage("provisioning-cleanup", resource=resource, namespace=namespace)
            set_stage("operations")
            yield adapter, bindings
        except BaseException as exc:
            failure = exc
            remember_failure(exc)
            raise
        finally:
            set_stage("resource-cleanup", resource=resource)
    # Contributor resource cleanup must not suppress a failure that escaped
    # the scenario body. Expected exceptions caught within the body are untouched.
    if failure is not None:
        raise failure


def stores(
    prefix: str,
    values: Sequence[tuple[str, bytes]],
    namespace: str = "experiment",
    *,
    probe: bool = False,
) -> list[Operation]:
    return [
        Operation(
            f"{prefix}-{i}", f"caller-{i}", namespace, "store", key=key, data=data, probe=probe
        )
        for i, (key, data) in enumerate(values)
    ]


def assert_successes(records: list[Observation]) -> list[Object]:
    assert all(item.outcome.receipt is not None and item.outcome.error is None for item in records)
    return committed_objects(records)


def assert_race(records: list[Observation], *, existing: Object | None = None) -> Object:
    writes = [item for item in records if item.operation.kind == "store"]
    successes = [item for item in writes if item.outcome.receipt is not None]
    assert successes, "No authoritative commitment"
    objects = committed_objects(successes)
    assert len(objects) == 1
    winner = objects[0]
    if existing is not None:
        assert winner == existing
    for item in writes:
        expected = (
            Outcome(receipt=winner.receipt)
            if item.operation.data == winner.data
            else Outcome(error="conflict")
        )
        assert item.outcome == expected, item
    return winner


def verify_objects(
    pool: WorkerPool,
    objects: Sequence[Object],
    timeout: float,
    prefix: str = "verify",
    *,
    conflicts: bool = False,
) -> None:
    """Verify original state through every available correctly configured caller."""
    set_stage("verification")
    planned: dict[str, list[tuple[Operation, Outcome]]] = {}
    for spec in pool.specs:
        for caller, binding in spec.callers.items():
            checks = []
            for i, item in enumerate(objects):
                if item.namespace != binding.expected_namespace:
                    continue
                if conflicts:
                    conflict = Operation(
                        f"{prefix}-{spec.label}-{caller}-{i}-conflict",
                        caller,
                        item.namespace,
                        "store",
                        key=item.key,
                        data=item.data + b"\xff",
                    )
                    checks.append((conflict, Outcome(error="conflict")))
                for kind in ("retrieve", "inspect", "store"):
                    op = Operation(
                        f"{prefix}-{spec.label}-{caller}-{i}-{kind}",
                        caller,
                        item.namespace,
                        kind,
                        key=item.key if kind == "store" else None,
                        data=item.data if kind == "store" else None,
                        blob_id=item.receipt.blob_id if kind != "store" else None,
                    )
                    expected = (
                        Outcome(data=item.data)
                        if kind == "retrieve"
                        else Outcome(receipt=item.receipt)
                    )
                    checks.append((op, expected))
            planned[caller] = checks
    # Interleave verification across callers instead of multiplying round trips.
    for index in range(max((len(checks) for checks in planned.values()), default=0)):
        batch = [checks[index] for checks in planned.values() if index < len(checks)]
        expected = {op.identity: outcome for op, outcome in batch}
        records = pool.batch([op for op, _ in batch], timeout)
        assert len(records) == len(batch)
        for record in records:
            assert record.outcome == expected[record.operation.identity]


def verify_reopened(binding: StorageBinding, objects: Sequence[Object], directory: Path) -> None:
    with WorkerPool(local_specs(binding, 1, "shared"), directory) as pool:
        verify_objects(pool, objects, pool.watchdogs.local, conflicts=True)


def require_linearizable(history: list[Observation]) -> None:
    result = check_history(history)
    assert result.verdict is Verdict.VALID, f"{result}; history={history}"


def run_independent(directory: Path, mode: str, *, identical: bool = False, count: int = 4) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        values = [
            (f"request-{i}", b"equal" if identical else f"bytes-{i}".encode()) for i in range(count)
        ]
        with WorkerPool(local_specs(binding, count, mode), directory / "workers") as pool:
            timeout = pool.watchdogs.multiprocess if mode == "process" else pool.watchdogs.local
            records = pool.batch(stores("independent", values), timeout)
            objects = assert_successes(records)
            assert len(objects) == count
            # For larger workloads verify all identities through a fresh caller;
            # the core multi-instance case checks every instance.
            if count <= 4:
                verify_objects(pool, objects, timeout)
        graceful_stop(adapter, binding)
        verify_reopened(binding, objects, directory / "reopened")


def run_identical(directory: Path, count: int) -> None:
    with configured(directory / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        with WorkerPool(local_specs(binding, count, "shared"), directory / "workers") as pool:
            records = pool.batch(
                stores("identical", [("same-key", b"same bytes")] * count), pool.watchdogs.local
            )
            winner = assert_race(records)
            assert all(item.outcome == Outcome(receipt=winner.receipt) for item in records)
        graceful_stop(adapter, binding)
        verify_reopened(binding, [winner], directory / "reopened")


def graceful_stop(adapter: PersistenceAdapter, binding: StorageBinding) -> None:
    set_stage(
        "graceful-shutdown", resource=binding.target.resource, namespace=binding.expected_namespace
    )
    adapter.graceful_stop(binding)
