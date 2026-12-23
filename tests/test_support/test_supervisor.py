"""S01–S10: independent verification against disposable synthetic process scopes."""

import ast
import json
import os
import queue
import subprocess
import sys
import time
from pathlib import Path
from threading import Thread

import pytest

from . import supervisor
from .supervisor import TestProcessSupervisor


def run_case(tmp_path: Path, case: str, timeout: float = 3) -> supervisor.SupervisionResult:
    return TestProcessSupervisor(timeout=timeout, cleanup=3).run(
        [sys.executable, "-m", "test_support.synthetic_scenarios", case],
        tmp_path / case,
        identity=f"synthetic-{case}",
    )


def read(result: supervisor.SupervisionResult, name: str) -> dict:
    return json.loads((Path(result.artifacts) / name).read_text())


def assert_clean(result: supervisor.SupervisionResult) -> None:
    assert result.cleanup_ok, result
    assert result.cleanup_error is None
    ownership = read(result, "ownership.json")
    assert ownership["pgid"] == result.pgid == ownership["leader"]
    assert ownership["supervisor_group"] == os.getpgrp() != result.pgid
    assert read(result, "cleanup.json")["verified_live_members"] == []
    # Success means the supervisor verified no live group members while its
    # actual ownership anchor was still unreaped, not a post-reap PID lookup.
    assert result.elapsed < result.deadline + 3.5


def test_s01_normal_completion(tmp_path: Path) -> None:
    result = run_case(tmp_path, "success")
    assert result.outcome == "success"
    assert_clean(result)
    assert read(result, "children.json")[0]["group"] == result.pgid
    assert "synthetic completed" in (Path(result.artifacts) / "stdout.log").read_text()


def test_s02_hung_provisioning(tmp_path: Path) -> None:
    result = run_case(tmp_path, "provisioning", 0.8)
    assert result.outcome == "timeout"
    assert result.stage["stage"] == "provisioning"
    assert read(result, "children.json")[0]["group"] == result.pgid
    assert_clean(result)


def test_s03_hung_operation(tmp_path: Path) -> None:
    result = run_case(tmp_path, "operation", 0.8)
    assert result.outcome == "timeout"
    assert result.stage["stage"] == "operation-batch"
    assert result.stage["details"]["outstanding"] == ["synthetic-caller"]
    assert "blocked at operation-batch" in (Path(result.artifacts) / "stdout.log").read_text()
    assert_clean(result)


def test_s04_hung_cleanup(tmp_path: Path) -> None:
    result = run_case(tmp_path, "cleanup", 0.8)
    assert read(result, "principal.json")["succeeded"] is True
    assert result.outcome == "timeout"
    assert result.stage["stage"] == "resource-cleanup"
    records = list((Path(result.artifacts) / "external-resources").glob("*.json"))
    assert (
        len(records) == 1
        and json.loads(records[0].read_text())["identity"] == "owned-disposable-namespace"
    )
    assert_clean(result)


def test_s05_descendant_survives_original_parent_exit(tmp_path: Path) -> None:
    result = run_case(tmp_path, "descendant")
    evidence = read(result, "orphan.json")
    assert evidence["parent_returncode"] == 0
    assert evidence["alive_after_parent_exit"] is True
    assert evidence["descendant"]["group"] == result.pgid
    assert result.outcome == "success"
    assert_clean(result)
    print(
        f"Exited original worker {evidence['parent']}; live descendant "
        f"{evidence['descendant']['pid']} before final owned-group cleanup; no live group members after cleanup."
    )


def test_s06_partial_worker_startup(tmp_path: Path) -> None:
    result = run_case(tmp_path, "partial-startup")
    assert result.outcome == "unexpected_failure"
    assert "synthetic third worker startup failure" in result.detail["traceback"]
    children = read(result, "children.json")
    assert len(children) == 2 and all(child["group"] == result.pgid for child in children)
    assert result.stage["stage"] == "worker-startup"
    assert_clean(result)


def test_s07_abnormal_controller_exit(tmp_path: Path) -> None:
    result = run_case(tmp_path, "abnormal")
    assert result.outcome == "abnormal"
    assert result.detail["returncode"] == 23
    assert read(result, "children.json")[0]["group"] == result.pgid
    assert_clean(result)


def test_s08_unrelated_process_preservation(tmp_path: Path) -> None:
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "from threading import Event; Event().wait()"],
        start_new_session=True,
    )
    try:
        result = run_case(tmp_path, "operation", 0.8)
        assert result.outcome == "timeout"
        assert_clean(result)
        assert (
            unrelated.poll() is None and os.getpgid(unrelated.pid) == unrelated.pid != result.pgid
        )
        print(
            f"Unrelated owned test process {unrelated.pid} still running outside group {result.pgid}."
        )
    finally:
        unrelated.kill()
        unrelated.wait(timeout=3)


@pytest.mark.parametrize(
    ("case", "outcome"),
    [
        ("success", "success"),
        ("assertion", "assertion_failure"),
        ("unexpected", "unexpected_failure"),
        ("pending", "pending"),
        ("cleanup-error", "unexpected_failure"),
    ],
)
def test_s09_outcomes(tmp_path: Path, case: str, outcome: str) -> None:
    result = run_case(tmp_path, case)
    assert result.outcome == outcome
    assert_clean(result)
    if case == "cleanup-error":
        assert read(result, "principal.json")["succeeded"]
        assert result.stage["stage"] == "resource-cleanup"
        assert "backend cleanup error" in result.detail["traceback"]


@pytest.mark.parametrize(
    ("case", "outcome"), [("success", "success"), ("assertion", "assertion_failure")]
)
def test_s09_unverified_scope_cleanup_is_separate_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, outcome: str
) -> None:
    actual = supervisor.live_group_members

    def unavailable(pgid: int, deadline: float) -> list[int]:
        raise RuntimeError("synthetic scope verification unavailable")

    # Actual termination is unchanged. Deliberately fail only confirmation.
    with monkeypatch.context() as guard:
        guard.setattr(supervisor, "live_group_members", unavailable)
        result = run_case(tmp_path, case)
    try:
        assert result.outcome == outcome
        assert not result.cleanup_ok
        assert result.cleanup_error and "verification unavailable" in result.cleanup_error
    finally:
        anchor = supervisor._unresolved_anchors[-1]
        assert anchor.pid == result.pgid
        deadline = time.monotonic() + 3
        while actual(result.pgid, deadline):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        anchor.wait(timeout=max(0, deadline - time.monotonic()))
        supervisor._unresolved_anchors.remove(anchor)


@pytest.mark.parametrize(
    ("case", "stage"),
    [
        ("partial-startup", "worker-startup"),
        ("assertion", "verification"),
        ("cleanup-error", "resource-cleanup"),
    ],
)
def test_s10_diagnostic_preservation(tmp_path: Path, case: str, stage: str) -> None:
    result = run_case(tmp_path, case)
    assert_clean(result)
    saved = read(result, "supervisor-result.json")
    assert saved["identity"] == f"synthetic-{case}"
    assert saved["stage"]["stage"] == stage
    assert saved["elapsed"] > 0 and saved["deadline"] == 3
    assert saved["pgid"] == result.pgid
    assert saved["detail"]["traceback"]
    assert saved["cleanup_ok"] is True
    assert (Path(result.artifacts) / "stdout.log").exists()
    assert (Path(result.artifacts) / "stderr.log").exists()


def test_remote_controller_disconnect(tmp_path: Path) -> None:
    directory = tmp_path / "remote"
    with (tmp_path / "relay.stderr").open("w") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-m", "test_support.synthetic_remote", str(directory)],
            cwd=Path(__file__).resolve().parents[1],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
        )
        assert process.stdout is not None and process.stdin is not None
        frames: queue.Queue[str] = queue.Queue()
        pipe = process.stdout
        Thread(target=lambda: frames.put(pipe.readline()), daemon=True).start()
        try:
            assert json.loads(frames.get(timeout=3)) == {"ready": True}
            process.stdin.close()
            assert process.wait(timeout=5) == 1
            result = json.loads((directory / "supervisor-result.json").read_text())
            assert result["outcome"] == "disconnected"
            assert result["cleanup_ok"] is True
            assert (
                json.loads((directory / "children.json").read_text())[0]["group"] == result["pgid"]
            )
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)


def test_generic_supervision_dependency_boundary() -> None:
    for name in ("supervisor.py", "scope.py", "scope_anchor.py", "watchdogs.py"):
        tree = ast.parse(Path(__file__).with_name(name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(
                    alias.name.split(".")[0] in sys.stdlib_module_names for alias in node.names
                )
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                assert (node.module or "").split(".")[0] in sys.stdlib_module_names


def test_remote_protocol_roundtrip(tmp_path: Path) -> None:
    directory = tmp_path / "relay"
    process = subprocess.Popen(
        [sys.executable, "-m", "test_support.synthetic_remote", str(directory), "stream-normal"],
        cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdin is not None and process.stdout is not None
    # Keep input open until the normal response and worker exit; no fake EOF.
    process.stdin.write('{"command":"probe"}\n')
    process.stdin.flush()
    frames: queue.Queue[str] = queue.Queue()
    pipe = process.stdout
    Thread(target=lambda: frames.put(pipe.readline()), daemon=True).start()
    try:
        assert json.loads(frames.get(timeout=3)) == {"echo": {"command": "probe"}}
        assert process.wait(timeout=5) == 0
        result = json.loads((directory / "supervisor-result.json").read_text())
        assert result["outcome"] == "success" and result["cleanup_ok"]
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=3)
        process.stdin.close()
