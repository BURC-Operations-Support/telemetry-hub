"""Architect-owned Group C pytest entry points, outside supervised scopes."""

from pathlib import Path

import pytest

from .concurrency_pending import pending_concurrency
from .concurrency_supervision import run_case

pytestmark = pending_concurrency


def test_c01_shared_instance(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c01_shared_instance", tmp_path, request, {})


def test_c02_independent_instances(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c02_independent_instances", tmp_path, request, {})


def test_c03_independent_processes(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c03_independent_processes", tmp_path, request, {})


def test_c04_same_content_distinct_keys(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c04_same_content_distinct_keys", tmp_path, request, {})


def test_c05_simultaneous_identical(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c05_simultaneous_identical", tmp_path, request, {})


@pytest.mark.parametrize("count", [12])
def test_c06_high_contention(tmp_path: Path, count: int, request: pytest.FixtureRequest) -> None:
    run_case("test_c06_high_contention", tmp_path, request, {"count": count})


@pytest.mark.blob_concurrency_extended
@pytest.mark.parametrize("count", [32, 64])
def test_c06_extended_contention(
    tmp_path: Path, count: int, request: pytest.FixtureRequest
) -> None:
    run_case("test_c06_extended_contention", tmp_path, request, {"count": count})


def test_c07_conflicting_unused_key(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c07_conflicting_unused_key", tmp_path, request, {})


def test_c08_mixed_identical_conflicting(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c08_mixed_identical_conflicting", tmp_path, request, {})


def test_c09_precommitted_priority(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c09_precommitted_priority", tmp_path, request, {})


def test_c10_concurrent_retrieve_inspect(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c10_concurrent_retrieve_inspect", tmp_path, request, {})


@pytest.mark.parametrize("mode", ["instances", "process"])
def test_c11_immediate_visibility(
    tmp_path: Path, mode: str, request: pytest.FixtureRequest
) -> None:
    run_case("test_c11_immediate_visibility", tmp_path, request, {"mode": mode})


def test_c12_atomic_publication(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c12_atomic_publication", tmp_path, request, {})


def test_c13_reads_during_writes(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c13_reads_during_writes", tmp_path, request, {})


def test_c14_concurrent_namespace_isolation(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c14_concurrent_namespace_isolation", tmp_path, request, {})


def test_c15_recovery_after_concurrency(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c15_recovery_after_concurrency", tmp_path, request, {})


@pytest.mark.parametrize("seed", [602, 20261223])
def test_c16_seeded_linearizability(
    tmp_path: Path, seed: int, request: pytest.FixtureRequest
) -> None:
    run_case("test_c16_seeded_linearizability", tmp_path, request, {"seed": seed})


@pytest.mark.blob_concurrency_extended
@pytest.mark.parametrize("seed", [7, 31, 629, 9001])
def test_c16_extended_histories(tmp_path: Path, seed: int, request: pytest.FixtureRequest) -> None:
    run_case("test_c16_extended_histories", tmp_path, request, {"seed": seed})


def test_c17_finite_workload_progress(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    run_case("test_c17_finite_workload_progress", tmp_path, request, {})
