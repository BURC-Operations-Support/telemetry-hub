"""Group D acceptance entry points; all backend lifecycle work is subordinate."""

import json
import sys
from pathlib import Path

import pytest
from test_support.supervisor import SupervisionResult, TestProcessSupervisor
from test_support.watchdogs import Watchdogs

from .concurrency_supervision import propagate
from .fault_contract import PendingFaultInjection
from .persistence_pending import PendingPersistence

pending = pytest.mark.xfail(
    strict=True,
    raises=(PendingPersistence, PendingFaultInjection),
    reason="Group D: concrete persistence or named genuine fault injection pending",
)
extended = pytest.mark.blob_fault_extended


def supervised(
    case: str, tmp_path: Path, request: pytest.FixtureRequest, **params: object
) -> SupervisionResult:
    watchdogs = Watchdogs.from_environment()
    timeout = (
        watchdogs.extended
        if request.node.get_closest_marker("blob_fault_extended")
        else watchdogs.routine
    )
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps({"case": case, "parameters": params, "directory": str(tmp_path / "scenario")})
    )
    return TestProcessSupervisor(timeout=timeout, cleanup=watchdogs.cleanup).run(
        [sys.executable, "-m", "blob_storage.fault_entrypoint", str(plan)],
        tmp_path / "supervision",
        identity=request.node.nodeid,
    )


def propagate_fault_result(result: SupervisionResult, request: pytest.FixtureRequest) -> None:
    original = result.detail.get("original_failure", {})
    if (
        result.cleanup_ok
        and result.outcome == "pending"
        and result.detail.get("exception") == "PendingFaultInjection"
        and original.get("exception") == "PendingFaultInjection"
        and original.get("stage", {}).get("stage") == "fault-injection"
    ):
        raise PendingFaultInjection(str(result.detail))
    propagate(result, request)


def run(case: str, tmp_path: Path, request: pytest.FixtureRequest, **params: object) -> None:
    propagate_fault_result(supervised(case, tmp_path, request, **params), request)


@pending
def test_d01_input_failure_before_ingestion(tmp_path, request):
    run("d01", tmp_path, request)


@pending
@pytest.mark.parametrize("position", [1, 1023, pytest.param(4096, marks=extended)])
def test_d02_input_failure_during_ingestion(tmp_path, request, position):
    run("d02", tmp_path, request, position=position)


@pending
def test_d03_output_failure(tmp_path, request):
    run("d03", tmp_path, request)


@pending
def test_d04_interrupted_new_write(tmp_path, request):
    run("d04", tmp_path, request)


@pending
def test_d05_incomplete_process_termination(tmp_path, request):
    run("d05", tmp_path, request)


@pending
def test_d06_lost_acknowledgement(tmp_path, request):
    run("d06", tmp_path, request)


@pending
@pytest.mark.parametrize("known", [False, True])
def test_d07_conflicting_uncertain_retry(tmp_path, request, known):
    run("d07", tmp_path, request, known=known)


@pending
@pytest.mark.parametrize(
    "kind",
    [
        "empty",
        "multichunk",
        pytest.param("large", marks=extended),
        "image",
        "deduplicable",
        pytest.param("single", marks=extended),
        pytest.param("compressible", marks=extended),
        pytest.param("bmp", marks=extended),
    ],
)
def test_d08_individual_acknowledgement_crash(tmp_path, request, kind):
    run("d08", tmp_path, request, kind=kind)


@pending
def test_d09_previously_acknowledged_state(tmp_path, request):
    run("d09", tmp_path, request)


@pending
def test_d10_payload_truncation(tmp_path, request):
    run("d10", tmp_path, request)


@pending
def test_d11_payload_modification(tmp_path, request):
    run("d11", tmp_path, request)


@pending
def test_d12_missing_acknowledged_payload(tmp_path, request):
    run("d12", tmp_path, request)


@pending
@pytest.mark.parametrize("fault", ["length", "digest", "identity", "association"])
def test_d13_metadata_corruption(tmp_path, request, fault):
    run("d13", tmp_path, request, fault=fault)


@pending
@pytest.mark.parametrize("delivery", ["delivered", "failed"])
def test_d14_corrupted_replay(tmp_path, request, delivery):
    run("d14", tmp_path, request, delivery=delivery)


@pending
@pytest.mark.parametrize("delivery", ["delivered", "failed"])
def test_d15_unavailable_before_operation(tmp_path, request, delivery):
    run("d15", tmp_path, request, delivery=delivery)


@pending
def test_d16_interruption_during_operation(tmp_path, request):
    run("d16", tmp_path, request)


@pending
@extended
def test_d17_concurrent_failure(tmp_path, request):
    run("d17", tmp_path, request)


@pending
def test_d18_namespace_failure_isolation(tmp_path, request):
    run("d18", tmp_path, request)


@pending
@pytest.mark.parametrize("delivery", ["delivered", "failed"])
def test_d19_diagnostics(tmp_path, request, delivery):
    run("d19", tmp_path, request, delivery=delivery)


@pending
@extended
@pytest.mark.parametrize("seed", [721, 20261223])
def test_d20_repeated_recovery(tmp_path, request, seed):
    run("d20", tmp_path, request, seed=seed)


def test_d22_suppressed_assertion(tmp_path, request):
    result = supervised("d22", tmp_path, request)
    assert result.cleanup_ok and result.outcome == "assertion_failure"
    assert result.detail["original_failure"]["message"] == "synthetic genuine behavioural assertion"
    with pytest.raises(AssertionError, match="synthetic genuine behavioural assertion"):
        propagate(result, request)


@pytest.mark.parametrize(
    "original, stage, expected",
    [
        ("PendingFaultInjection", "fault-injection", PendingFaultInjection),
        ("AssertionError", "fault-injection", RuntimeError),
        ("PendingFaultInjection", "resource-cleanup", RuntimeError),
    ],
)
def test_fault_pending_mapping(request, original, stage, expected):
    # Synthetic protocol record verifies eligibility without needing a backend
    # or modifying the real contributor composition point.
    result = SupervisionResult(
        "synthetic fault marker",
        "pending",
        {
            "exception": "PendingFaultInjection",
            "original_failure": {
                "exception": original,
                "stage": {"stage": stage},
            },
        },
        {"stage": "resource-cleanup"},
        0.1,
        120,
        1,
        True,
        None,
        "synthetic",
    )
    with pytest.raises(expected):
        propagate_fault_result(result, request)
