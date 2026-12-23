"""Blob-specific pytest outcome mapping; generic supervisor has no blob dependency."""

import json
import sys
from pathlib import Path

import pytest
from test_support.supervisor import SupervisionResult, TestProcessSupervisor
from test_support.watchdogs import Watchdogs

from .persistence_pending import PendingPersistence


def propagate(result: SupervisionResult, request: pytest.FixtureRequest) -> None:
    message = (
        f"{result.identity}: {result.outcome}, cleanup_ok={result.cleanup_ok}, "
        f"elapsed={result.elapsed:.3f}s, deadline={result.deadline}s, stage={result.stage}, "
        f"detail={result.detail}, cleanup_error={result.cleanup_error}, artifacts={result.artifacts}"
    )
    if not result.cleanup_ok or result.outcome == "timeout":
        request.session.shouldstop = message
        raise AssertionError(message)
    if result.outcome == "success":
        return
    if result.outcome == "pending" and result.detail.get("exception") == "PendingPersistence":
        original = result.detail.get("original_failure", {})
        # A cleanup callback must not mask an earlier behavioural failure as
        # pending implementation. Only the declared unfinished provisioning
        # operation is eligible for the Group C strict marker.
        if (
            original.get("exception") == "PendingPersistence"
            and original.get("stage", {}).get("stage") == "provisioning"
        ):
            raise PendingPersistence(message)
    if result.outcome == "assertion_failure":
        raise AssertionError(message)
    # Explicit mapping, never load arbitrary exception classes from child data.
    raise RuntimeError(message)


def run_case(
    case: str, tmp_path: Path, request: pytest.FixtureRequest, parameters: dict[str, object]
) -> None:
    watchdogs = Watchdogs.from_environment()
    timeout = (
        watchdogs.extended
        if request.node.get_closest_marker("blob_concurrency_extended")
        else watchdogs.routine
    )
    plan = tmp_path / "case.json"
    plan.write_text(
        json.dumps(
            {"case": case, "parameters": parameters, "directory": str(tmp_path / "scenario")}
        )
    )
    result = TestProcessSupervisor(timeout=timeout, cleanup=watchdogs.cleanup).run(
        [sys.executable, "-m", "blob_storage.concurrency_entrypoint", str(plan)],
        tmp_path / "supervision",
        identity=request.node.nodeid,
    )
    propagate(result, request)
