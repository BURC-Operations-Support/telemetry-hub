"""Architect-owned checker and orchestration self-tests, without a storage backend."""

import ast
import sys
from pathlib import Path
from uuid import UUID

import pytest

from .concurrency_model import Observation, Operation, Outcome, Verdict, check_history, metadata
from .concurrency_supervision import run_case

A = UUID(int=1)
B = UUID(int=2)


def observation(
    identity: str,
    start: int,
    end: int,
    outcome: Outcome,
    *,
    key: str = "key",
    data: bytes = b"A",
    kind: str = "store",
    blob_id: UUID | None = None,
    namespace: str = "ns",
    domain: str = "local",
    dispatched: int | None = None,
    received: int | None = None,
) -> Observation:
    if kind == "store":
        op = Operation(identity, identity, namespace, "store", key=key, data=data)
    elif kind == "retrieve":
        op = Operation(identity, identity, namespace, "retrieve", blob_id=blob_id)
    else:
        op = Operation(identity, identity, namespace, "inspect", blob_id=blob_id)
    return Observation(
        op,
        outcome,
        start,
        end,
        domain,
        start if dispatched is None else dispatched,
        end if received is None else received,
    )


def test_checker_valid_sequential() -> None:
    receipt = metadata(A, b"A")
    history = [
        observation("store", 1, 2, Outcome(receipt=receipt)),
        observation("retrieve", 3, 4, Outcome(data=b"A"), kind="retrieve", blob_id=A),
        observation("inspect", 5, 6, Outcome(receipt=receipt), kind="inspect", blob_id=A),
        observation("replay", 7, 8, Outcome(receipt=receipt)),
    ]
    assert check_history(history).verdict is Verdict.VALID


def test_checker_valid_overlap_winner_invoked_later() -> None:
    history = [
        observation("early-conflict", 1, 8, Outcome(error="conflict")),
        observation("late-winner", 2, 5, Outcome(receipt=metadata(B, b"B")), data=b"B"),
    ]
    result = check_history(history)
    assert result.verdict is Verdict.VALID
    assert result.ordering == ("late-winner", "early-conflict")


def test_checker_valid_overlapping_missing_read() -> None:
    history = [
        observation("store", 1, 8, Outcome(receipt=metadata(A, b"A"))),
        observation("read", 2, 6, Outcome(error="missing"), kind="retrieve", blob_id=A),
    ]
    assert check_history(history).verdict is Verdict.VALID


@pytest.mark.parametrize(
    "case",
    [
        "duplicate-key",
        "duplicate-id",
        "conflicting-success",
        "wrong-content",
        "wrong-metadata",
        "wrong-inspection",
        "cross-namespace",
        "late-conflict",
    ],
)
def test_checker_rejects_illegal_histories(case: str) -> None:
    receipt = metadata(A, b"A")
    initial = observation("initial", 1, 3, Outcome(receipt=receipt))
    prohibited = {
        "duplicate-key": observation("other", 2, 4, Outcome(receipt=metadata(B, b"A"))),
        "duplicate-id": observation("other", 2, 4, Outcome(receipt=receipt), key="other"),
        "conflicting-success": observation(
            "other", 2, 4, Outcome(receipt=metadata(B, b"B")), data=b"B"
        ),
        "wrong-content": observation("other", 4, 5, Outcome(data=b"B"), kind="retrieve", blob_id=A),
        "wrong-metadata": observation(
            "other", 4, 5, Outcome(receipt=metadata(B, b"B")), data=b"A", key="other"
        ),
        "wrong-inspection": observation(
            "other", 4, 5, Outcome(receipt=metadata(B, b"A")), kind="inspect", blob_id=A
        ),
        "cross-namespace": observation(
            "other", 4, 5, Outcome(data=b"A"), kind="retrieve", blob_id=A, namespace="other"
        ),
        "late-conflict": observation("other", 4, 5, Outcome(receipt=metadata(B, b"B")), data=b"B"),
    }
    assert check_history([initial, prohibited[case]]).verdict is Verdict.INVALID


def test_checker_rejects_missing_after_ack_across_unrelated_clocks() -> None:
    history = [
        observation(
            "store",
            900,
            950,
            Outcome(receipt=metadata(A, b"A")),
            domain="host-a",
            dispatched=1,
            received=2,
        ),
        observation(
            "read",
            1,
            2,
            Outcome(error="missing"),
            kind="retrieve",
            blob_id=A,
            domain="host-b",
            dispatched=3,
            received=4,
        ),
    ]
    assert check_history(history).verdict is Verdict.INVALID
    # When controller intervals overlap, independent host clocks cannot decide order.
    history[1] = observation(
        "read",
        1,
        2,
        Outcome(error="missing"),
        kind="retrieve",
        blob_id=A,
        domain="host-b",
        dispatched=1,
        received=3,
    )
    assert check_history(history).verdict is Verdict.VALID


def test_checker_exhaustion_is_inconclusive() -> None:
    history = [observation("store", 1, 2, Outcome(receipt=metadata(A, b"A")))]
    assert check_history(history, max_states=0).verdict is Verdict.INCONCLUSIVE
    assert check_history(history, timeout=0).verdict is Verdict.INCONCLUSIVE


def test_worker_timeout_kills_disposable_child(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    run_case("test_worker_timeout_kills_disposable_child", tmp_path, request, {})


def test_worker_prepare_shutdown_protocol(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_worker_prepare_shutdown_protocol", tmp_path, request, {})


def test_barrier_timeout_is_bounded() -> None:
    from threading import Barrier, BrokenBarrierError

    barrier = Barrier(2, timeout=0.05)
    with pytest.raises(BrokenBarrierError):
        barrier.wait()
    assert barrier.broken


def test_concurrency_architecture_import_boundary() -> None:
    # No concrete backend construction is referenced by architectural test bodies.
    tree = ast.parse(Path(__file__).with_name("concurrency_cases.py").read_text())
    permitted = {
        "random",
        "pathlib",
        "pytest",
        "concurrency_controller",
        "concurrency_model",
        "concurrency_pending",
        "concurrency_scenarios",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name in permitted for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module in permitted
    subprocess_path = Path(__file__).resolve().parents[1]
    # Existing ARCH02 prohibits infrastructure imports; also forbid any test
    # package import by the public service contract.
    import subprocess

    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib.abc, sys
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith(("telemetryhub.infrastructure", "telemetryhub.postgres_adapter",
                                "psycopg", "blob_storage", "tests", "test_support")):
            raise AssertionError(fullname)
sys.meta_path.insert(0, Guard())
from telemetryhub.blob_storage import BlobStorageService
""",
        ],
        cwd=subprocess_path,
        check=True,
        timeout=20,
    )


def test_worker_history_wire_roundtrip(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_worker_history_wire_roundtrip", tmp_path, request, {})
