"""Subordinate Group C scenario bodies; invoked only inside owned scopes."""

import random
from pathlib import Path

from .concurrency_controller import WorkerPool, WorkerSpec, local_specs
from .concurrency_model import Operation, Outcome, committed_objects
from .concurrency_scenarios import (
    assert_race,
    assert_successes,
    configured,
    graceful_stop,
    require_linearizable,
    run_identical,
    run_independent,
    stores,
    verify_objects,
    verify_reopened,
)


def test_c01_shared_instance(tmp_path: Path) -> None:
    run_independent(tmp_path, "shared")


def test_c02_independent_instances(tmp_path: Path) -> None:
    run_independent(tmp_path, "instances")


def test_c03_independent_processes(tmp_path: Path) -> None:
    with configured(tmp_path / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        with WorkerPool(local_specs(binding, 4, "process"), tmp_path / "workers") as pool:
            assert len({worker["pid"] for worker in pool.identities}) == 4
            independent = pool.batch(
                stores("independent", [(f"key-{i}", bytes([i])) for i in range(4)]),
                pool.watchdogs.multiprocess,
            )
            assert len(assert_successes(independent)) == 4
            identical = pool.batch(
                stores("identical", [("same", b"same")] * 4), pool.watchdogs.multiprocess
            )
            assert all(item.outcome.receipt is not None for item in identical)
            assert len(committed_objects(identical)) == 1
            race = pool.batch(
                stores("race", [("race", b"A"), ("race", b"B"), ("race", b"A"), ("race", b"B")]),
                pool.watchdogs.multiprocess,
            )
            assert_race(race)
            require_linearizable(pool.observations)
            expected = committed_objects(pool.observations)
        graceful_stop(adapter, binding)
        verify_reopened(binding, expected, tmp_path / "reopened")


def test_c04_same_content_distinct_keys(tmp_path: Path) -> None:
    run_independent(tmp_path, "instances", identical=True)


def test_c05_simultaneous_identical(tmp_path: Path) -> None:
    run_identical(tmp_path, 4)


def test_c06_high_contention(tmp_path: Path, count: int) -> None:
    run_identical(tmp_path, count)


def test_c06_extended_contention(tmp_path: Path, count: int) -> None:
    run_identical(tmp_path, count)


def conflicting_unused_key(tmp_path: Path, values: list[bytes]) -> None:
    with configured(tmp_path / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        with WorkerPool(
            local_specs(binding, len(values), "instances"), tmp_path / "workers"
        ) as pool:
            records = pool.batch(
                stores("race", [("unused", data) for data in values]), pool.watchdogs.local
            )
            winner = assert_race(records)
            require_linearizable(records)
        graceful_stop(adapter, binding)
        verify_reopened(binding, [winner], tmp_path / "reopened")


def test_c07_conflicting_unused_key(tmp_path: Path) -> None:
    conflicting_unused_key(tmp_path, [b"A", b"B"])


def test_c08_mixed_identical_conflicting(tmp_path: Path) -> None:
    conflicting_unused_key(tmp_path, [b"A", b"B", b"C", b"A", b"B", b"C"])


def test_c09_precommitted_priority(tmp_path: Path) -> None:
    with configured(tmp_path / "resource") as (_, bindings):
        binding = bindings["experiment"]
        with WorkerPool(local_specs(binding, 4, "instances"), tmp_path / "workers") as pool:
            original = assert_successes(
                pool.batch(stores("original", [("fixed", b"original")]), pool.watchdogs.local)
            )[0]
            records = pool.batch(
                stores(
                    "retry",
                    [
                        ("fixed", b"new"),
                        ("fixed", b"original"),
                        ("fixed", b"bad"),
                        ("fixed", b"original"),
                    ],
                ),
                pool.watchdogs.local,
            )
            assert_race(records, existing=original)
            verify_objects(pool, [original], pool.watchdogs.local)


def test_c10_concurrent_retrieve_inspect(tmp_path: Path) -> None:
    with configured(tmp_path / "resource") as (_, bindings):
        with WorkerPool(
            local_specs(bindings["experiment"], 4, "shared"), tmp_path / "workers"
        ) as pool:
            objects = assert_successes(
                pool.batch(
                    stores("seed", [("one", b"\x00one"), ("two", b"two\xff")]), pool.watchdogs.local
                )
            )
            operations = [
                Operation(
                    f"read-{i}",
                    f"caller-{i}",
                    "experiment",
                    kind,
                    blob_id=objects[i % 2].receipt.blob_id,
                )
                for i, kind in enumerate(("retrieve", "retrieve", "inspect", "inspect"))
            ]
            records = pool.batch(operations, pool.watchdogs.local)
            for item in records:
                expected = next(
                    obj for obj in objects if obj.receipt.blob_id == item.operation.blob_id
                )
                assert item.outcome == (
                    Outcome(data=expected.data)
                    if item.operation.kind == "retrieve"
                    else Outcome(receipt=expected.receipt)
                )
            reversed_ops = [
                Operation(
                    f"second-{op.identity}",
                    op.caller,
                    op.namespace,
                    "inspect" if op.kind == "retrieve" else "retrieve",
                    blob_id=op.blob_id,
                )
                for op in operations
            ]
            for item in pool.batch(reversed_ops, pool.watchdogs.local):
                expected = next(
                    obj for obj in objects if obj.receipt.blob_id == item.operation.blob_id
                )
                assert item.outcome == (
                    Outcome(data=expected.data)
                    if item.operation.kind == "retrieve"
                    else Outcome(receipt=expected.receipt)
                )
            require_linearizable(pool.observations)


def test_c11_immediate_visibility(tmp_path: Path, mode: str) -> None:
    with configured(tmp_path / "resource") as (_, bindings):
        with WorkerPool(local_specs(bindings["experiment"], 2, mode), tmp_path / "workers") as pool:
            timeout = pool.watchdogs.multiprocess if mode == "process" else pool.watchdogs.local
            original = assert_successes(
                pool.batch(stores("write", [("immediate", b"visible")]), timeout)
            )[0]
            records = pool.batch(
                [
                    Operation(
                        "observe-read",
                        "caller-1",
                        "experiment",
                        "retrieve",
                        blob_id=original.receipt.blob_id,
                    )
                ],
                timeout,
            )
            assert records[0].outcome == Outcome(data=original.data)
            records = pool.batch(
                [
                    Operation(
                        "observe-inspect",
                        "caller-1",
                        "experiment",
                        "inspect",
                        blob_id=original.receipt.blob_id,
                    )
                ],
                timeout,
            )
            assert records[0].outcome == Outcome(receipt=original.receipt)


def test_c12_atomic_publication(tmp_path: Path) -> None:
    with configured(tmp_path / "resource") as (_, bindings):
        with WorkerPool(
            local_specs(bindings["experiment"], 4, "instances"), tmp_path / "workers"
        ) as pool:
            records = pool.batch(
                stores("publish", [("replay", bytes(range(256)) * 32)] * 4, probe=True),
                pool.watchdogs.local,
            )
            writes = [item for item in records if item.operation.kind == "store"]
            winner = assert_race(writes)
            assert len(records) == 12
            assert all(item.outcome.receipt == winner.receipt for item in writes)
            require_linearizable(records)


def test_c13_reads_during_writes(tmp_path: Path) -> None:
    with configured(tmp_path / "resource") as (_, bindings):
        with WorkerPool(
            local_specs(bindings["experiment"], 4, "instances"), tmp_path / "workers"
        ) as pool:
            old = assert_successes(
                pool.batch(stores("seed", [("old", b"previous")]), pool.watchdogs.local)
            )[0]
            operations = stores("new", [("new-1", b"one"), ("new-2", b"two")]) + [
                Operation(
                    "read-old", "caller-2", "experiment", "retrieve", blob_id=old.receipt.blob_id
                ),
                Operation(
                    "inspect-old", "caller-3", "experiment", "inspect", blob_id=old.receipt.blob_id
                ),
            ]
            records = pool.batch(operations, pool.watchdogs.local)
            assert (
                len(assert_successes([item for item in records if item.operation.kind == "store"]))
                == 2
            )
            require_linearizable(pool.observations)
            verify_objects(pool, committed_objects(pool.observations), pool.watchdogs.local)


def test_c14_concurrent_namespace_isolation(tmp_path: Path) -> None:
    with configured(tmp_path / "resource", ("alpha", "beta")) as (adapter, bindings):
        command = local_specs(bindings["alpha"], 1, "process")[0].command
        specs = [
            WorkerSpec(f"worker-{i}", command, {f"caller-{i}": bindings[namespace]})
            for i, namespace in enumerate(("alpha", "alpha", "beta", "beta"))
        ]
        with WorkerPool(specs, tmp_path / "workers") as pool:
            ops = [
                Operation(
                    f"initial-{i}", f"caller-{i}", ns, "store", key="shared", data=ns.encode()
                )
                for i, ns in enumerate(("alpha", "alpha", "beta", "beta"))
            ]
            objects = assert_successes(pool.batch(ops, pool.watchdogs.multiprocess))
            assert len(objects) == 2
            a, b = sorted(objects, key=lambda item: item.namespace)
            ops = [
                Operation("foreign-a", "caller-0", "alpha", "retrieve", blob_id=b.receipt.blob_id),
                Operation("retry-a", "caller-1", "alpha", "store", key="shared", data=a.data),
                Operation("foreign-b", "caller-2", "beta", "inspect", blob_id=a.receipt.blob_id),
                Operation("conflict-b", "caller-3", "beta", "store", key="shared", data=b"wrong"),
            ]
            pool.batch(ops, pool.watchdogs.multiprocess)
            pool.batch(
                [
                    Operation("add-a", "caller-0", "alpha", "store", key="new", data=b"new-a"),
                    Operation("read-a", "caller-1", "alpha", "retrieve", blob_id=a.receipt.blob_id),
                    Operation("add-b", "caller-2", "beta", "store", key="new", data=b"new-b"),
                    Operation("read-b", "caller-3", "beta", "retrieve", blob_id=b.receipt.blob_id),
                ],
                pool.watchdogs.multiprocess,
            )
            require_linearizable(pool.observations)
            objects = committed_objects(pool.observations)
            assert len(objects) == 4
        for namespace, binding in bindings.items():
            graceful_stop(adapter, binding)
            with WorkerPool(
                local_specs(binding, 1, "shared"), tmp_path / f"reopen-{namespace}"
            ) as pool:
                verify_objects(pool, objects, pool.watchdogs.local)
                foreign = next(item for item in objects if item.namespace != namespace)
                records = pool.batch(
                    [
                        Operation(
                            "foreign",
                            "caller-0",
                            namespace,
                            "retrieve",
                            blob_id=foreign.receipt.blob_id,
                        )
                    ],
                    pool.watchdogs.local,
                )
                assert records[0].outcome == Outcome(error="missing")


def test_c15_recovery_after_concurrency(tmp_path: Path) -> None:
    with configured(tmp_path / "resource") as (adapter, bindings):
        binding = bindings["experiment"]
        with WorkerPool(local_specs(binding, 4, "process"), tmp_path / "workers") as pool:
            records = pool.batch(
                stores(
                    "recover",
                    [
                        ("distinct", b"one"),
                        ("contended", b"A"),
                        ("contended", b"A"),
                        ("contended", b"B"),
                    ],
                ),
                pool.watchdogs.multiprocess,
            )
            require_linearizable(records)
            objects = committed_objects(records)
            assert len(objects) == 2
        graceful_stop(adapter, binding)
        verify_reopened(binding, objects, tmp_path / "reopened")


def model_sequence(tmp_path: Path, seed: int, rounds: int) -> None:
    rng = random.Random(seed)
    with configured(tmp_path / "resource") as (_, bindings):
        with WorkerPool(
            local_specs(bindings["experiment"], 4, "process"), tmp_path / "workers"
        ) as pool:
            original = assert_successes(
                pool.batch(stores("initial", [("base", b"base")]), pool.watchdogs.multiprocess)
            )[0]
            try:
                for round_index in range(rounds):
                    ops = []
                    choices = ["independent", "retry", "conflict", "retrieve", "inspect"]
                    selected = (
                        ["independent", "retry", "conflict", "retrieve"]
                        if round_index == 0
                        else ["inspect", *[rng.choice(choices) for _ in range(3)]]
                    )
                    rng.shuffle(selected)
                    for i, kind in enumerate(selected):
                        identity = f"round-{round_index}-{i}"
                        if kind in ("retrieve", "inspect"):
                            op = Operation(
                                identity,
                                f"caller-{i}",
                                "experiment",
                                kind,
                                blob_id=original.receipt.blob_id,
                            )
                        else:
                            key = identity if kind == "independent" else "base"
                            data = b"base" if kind == "retry" else rng.randbytes(5)
                            op = Operation(
                                identity, f"caller-{i}", "experiment", "store", key=key, data=data
                            )
                        ops.append(op)
                    pool.batch(ops, pool.watchdogs.multiprocess)
                require_linearizable(pool.observations)
                verify_objects(
                    pool, committed_objects(pool.observations), pool.watchdogs.multiprocess
                )
            except Exception as exc:
                exc.add_note(f"Concurrent seed={seed}; history={pool.observations}")
                raise


def test_c16_seeded_linearizability(tmp_path: Path, seed: int) -> None:
    model_sequence(tmp_path, seed, 2)


def test_c16_extended_histories(tmp_path: Path, seed: int) -> None:
    model_sequence(tmp_path, seed, 4)


def test_c17_finite_workload_progress(tmp_path: Path) -> None:
    with configured(tmp_path / "resource") as (_, bindings):
        with WorkerPool(
            local_specs(bindings["experiment"], 6, "shared"), tmp_path / "workers"
        ) as pool:
            for cycle in range(3):
                values = [(f"key-{cycle}-{i}", bytes([cycle, i])) for i in range(6)]
                assert (
                    len(
                        assert_successes(
                            pool.batch(stores(f"cycle-{cycle}", values), pool.watchdogs.local)
                        )
                    )
                    == 6
                )
            verify_objects(pool, committed_objects(pool.observations), pool.watchdogs.local)
