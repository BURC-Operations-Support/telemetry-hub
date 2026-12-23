"""Controller for extended networked and independent-host deployment qualification.

Requires explicitly preprovisioned disposable namespaces on the real backend.
The controller launches configured workers; it never provisions infrastructure
or initiates hardware faults.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from test_support.supervisor import TestProcessSupervisor
from test_support.watchdogs import validate_overall

from .concurrency_controller import WorkerPool, WorkerSpec
from .concurrency_model import Operation, Outcome, committed_objects, precedes
from .concurrency_protocol import Watchdogs, encode_operation, encode_outcome
from .concurrency_scenarios import (
    assert_race,
    assert_successes,
    require_linearizable,
    verify_objects,
)
from .persistence_harness import decode_binding


def serialize_history(pool: WorkerPool) -> list[dict[str, Any]]:
    return [
        {
            "operation": encode_operation(item.operation),
            "outcome": encode_outcome(item.outcome),
            "invoked": item.invoked,
            "completed": item.completed,
            "clock_domain": item.clock_domain,
            "dispatched": item.dispatched,
            "received": item.received,
        }
        for item in pool.observations
    ]


def qualify(plan: dict[str, Any], directory: Path, mode: str, watchdogs: Watchdogs) -> None:
    clients = plan["clients"]
    assert len(clients) == 2, "Supply two independently launched clients"
    assert plan["revision"] and plan["topology"]
    assert len({client["label"] for client in clients}) == 2
    if mode == "physical":
        assert all(client["physical_host_id"] for client in clients)
        assert len({client["physical_host_id"] for client in clients}) == 2
    specs = []
    for i, client in enumerate(clients):
        primary, secondary = decode_binding(client["primary"]), decode_binding(client["secondary"])
        assert primary.target.namespace == primary.expected_namespace
        assert secondary.target.namespace == secondary.expected_namespace
        assert primary.expected_namespace != secondary.expected_namespace
        specs.append(
            WorkerSpec(
                client["label"],
                tuple(client["command"]),
                {f"primary-{i}": primary, f"secondary-{i}": secondary},
                clock_domain=client["label"],
            )
        )
    for name in ("primary", "secondary"):
        first, second = (specs[i].callers[f"{name}-{i}"] for i in range(2))
        assert (first.expected_identity, first.expected_namespace) == (
            second.expected_identity,
            second.expected_namespace,
        )
    primary_ns = specs[0].callers["primary-0"].expected_namespace
    secondary_ns = specs[0].callers["secondary-0"].expected_namespace
    timeout = watchdogs.distributed if mode == "physical" else watchdogs.network
    directory.mkdir(parents=True, exist_ok=False)
    report = {
        "mode": mode,
        "revision": plan["revision"],
        "topology": plan["topology"],
        "clients": [
            {"label": client["label"], "physical_host_id": client.get("physical_host_id")}
            for client in clients
        ],
        "namespaces": [primary_ns, secondary_ns],
        "watchdogs": vars(watchdogs),
        "synchronization": "controller prepare/armed then concurrent go; controller causal observations, worker clocks only within clock domain",
        "status": "failed_or_incomplete",
        "history": [],
        "reopen_history": [],
        "planned": [],
    }
    path = directory / "report.json"

    def write_report() -> None:
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    def batch(pool: WorkerPool, ops: list[Operation]):
        report["planned"].extend(encode_operation(op) for op in ops)
        return pool.batch(ops, timeout)

    write_report()
    with WorkerPool(specs, directory / "initial", watchdogs) as pool:
        report["worker_identities"] = pool.identities
        assert all(item.get("scope_supervised") is True for item in pool.identities)
        try:

            def writes(prefix: str, keys: list[str], values: list[bytes]) -> list[Operation]:
                return [
                    Operation(
                        f"{prefix}-{i}", f"{name}-{index}", ns, "store", key=keys[i], data=values[i]
                    )
                    for i, (name, index, ns) in enumerate(
                        [
                            ("primary", 0, primary_ns),
                            ("primary", 1, primary_ns),
                            ("secondary", 0, secondary_ns),
                            ("secondary", 1, secondary_ns),
                        ]
                    )
                ]

            assert (
                len(
                    assert_successes(
                        batch(
                            pool,
                            writes(
                                "independent",
                                ["a", "b", "a", "b"],
                                [b"one", b"two", b"three", b"four"],
                            ),
                        )
                    )
                )
                == 4
            )
            same = batch(pool, writes("identical", ["same"] * 4, [b"p", b"p", b"s", b"s"]))
            assert len(assert_successes(same)) == 2
            conflicts = batch(pool, writes("conflict", ["conflict"] * 4, [b"x", b"y", b"q", b"r"]))
            for ns in (primary_ns, secondary_ns):
                assert_race([record for record in conflicts if record.operation.namespace == ns])
            immediate = assert_successes(
                batch(
                    pool,
                    [
                        Operation(
                            "ack",
                            "primary-0",
                            primary_ns,
                            "store",
                            key="visible",
                            data=b"immediate",
                        )
                    ],
                )
            )[0]
            reads = batch(
                pool,
                [
                    Operation(
                        "visibility-read",
                        "primary-1",
                        primary_ns,
                        "retrieve",
                        blob_id=immediate.receipt.blob_id,
                    )
                ],
            )
            assert reads[0].outcome == Outcome(data=immediate.data)
            inspected = batch(
                pool,
                [
                    Operation(
                        "visibility-inspect",
                        "primary-1",
                        primary_ns,
                        "inspect",
                        blob_id=immediate.receipt.blob_id,
                    )
                ],
            )
            assert inspected[0].outcome == Outcome(receipt=immediate.receipt)
            require_linearizable(pool.observations)
            report["checked_prefix_precedence"] = [
                [a.operation.identity, b.operation.identity]
                for a in pool.observations
                for b in pool.observations
                if precedes(a, b)
            ]
            existing = committed_objects(pool.observations)
            foreign = next(item for item in existing if item.namespace == secondary_ns)
            records = batch(
                pool,
                [
                    Operation(
                        "new-write", "primary-0", primary_ns, "store", key="new", data=b"new"
                    ),
                    Operation(
                        "concurrent-read",
                        "primary-1",
                        primary_ns,
                        "retrieve",
                        blob_id=immediate.receipt.blob_id,
                    ),
                    Operation(
                        "secondary-write",
                        "secondary-0",
                        secondary_ns,
                        "store",
                        key="new",
                        data=b"other",
                    ),
                    Operation(
                        "concurrent-inspect",
                        "secondary-1",
                        secondary_ns,
                        "inspect",
                        blob_id=foreign.receipt.blob_id,
                    ),
                ],
            )
            for item in records:
                if item.operation.kind == "retrieve":
                    assert item.outcome == Outcome(data=immediate.data)
                elif item.operation.kind == "inspect":
                    assert item.outcome == Outcome(receipt=foreign.receipt)
            assert (
                len(assert_successes([item for item in records if item.operation.kind == "store"]))
                == 2
            )
            cross = batch(
                pool,
                [
                    Operation(
                        "cross-primary",
                        "primary-0",
                        primary_ns,
                        "retrieve",
                        blob_id=foreign.receipt.blob_id,
                    ),
                    Operation(
                        "cross-secondary",
                        "secondary-0",
                        secondary_ns,
                        "retrieve",
                        blob_id=immediate.receipt.blob_id,
                    ),
                ],
            )
            assert all(item.outcome == Outcome(error="missing") for item in cross)
            expected = committed_objects(pool.observations)
            verify_objects(pool, expected, timeout)
        finally:
            report["history"] = serialize_history(pool)
            write_report()
    with WorkerPool(specs, directory / "reopened", watchdogs) as pool:
        report["reopened_worker_identities"] = pool.identities
        assert all(item.get("scope_supervised") is True for item in pool.identities)
        try:
            verify_objects(pool, expected, timeout)
            cross = batch(
                pool,
                [
                    Operation(
                        "reopen-cross-primary",
                        "primary-0",
                        primary_ns,
                        "retrieve",
                        blob_id=foreign.receipt.blob_id,
                    ),
                    Operation(
                        "reopen-cross-secondary",
                        "secondary-0",
                        secondary_ns,
                        "retrieve",
                        blob_id=immediate.receipt.blob_id,
                    ),
                ],
            )
            assert all(item.outcome == Outcome(error="missing") for item in cross)
        finally:
            report["reopen_history"] = serialize_history(pool)
            write_report()
    report["status"] = (
        "behavioral_cases_passed_pending_physical_evidence_review"
        if mode == "physical"
        else "networked_behavioral_cases_passed_pending_topology_evidence_review"
    )
    write_report()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=["networked", "physical"], required=True)
    parser.add_argument("--batch-timeout", type=float)
    parser.add_argument("--overall-timeout", type=float, required=True)
    args = parser.parse_args()
    options = (
        {}
        if args.batch_timeout is None
        else {("distributed" if args.mode == "physical" else "network"): args.batch_timeout}
    )
    timeout = validate_overall(args.overall_timeout)
    watchdogs = Watchdogs.from_environment()
    if options:
        from dataclasses import replace

        watchdogs = replace(watchdogs, **options)
    args.output.mkdir(parents=True, exist_ok=False)
    plan = args.output / "controller-plan.json"
    plan.write_text(
        json.dumps(
            {
                "case": "qualification",
                "plan": json.loads(args.plan.read_text()),
                "directory": str((args.output / "qualification").resolve()),
                "mode": args.mode,
                "watchdogs": vars(watchdogs),
            }
        )
    )
    result = TestProcessSupervisor(timeout=timeout, cleanup=watchdogs.cleanup).run(
        [sys.executable, "-m", "blob_storage.concurrency_entrypoint", str(plan.resolve())],
        args.output / "supervision",
        identity=f"Group C {args.mode} qualification",
    )
    print(
        f"Qualification result: {result.outcome}; cleanup_ok={result.cleanup_ok}; evidence={result.artifacts}"
    )
    if result.outcome != "success" or not result.cleanup_ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
