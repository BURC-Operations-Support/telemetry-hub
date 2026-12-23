"""Disposable non-storage scenarios for the supervisor's independent self-tests."""

import json
import os
import subprocess
import sys
import time
from threading import Event

from .scope import atomic_json, record_external_resource, run_scenario, scope_directory, set_stage
from .supervisor import live_group_members


class SyntheticPending(NotImplementedError):
    pass


CHILD = """
import json, os, threading
print(json.dumps({"pid": os.getpid(), "group": os.getpgrp()}), flush=True)
threading.Event().wait()
"""


def blocked_child() -> dict:
    process = subprocess.Popen([sys.executable, "-c", CHILD], stdout=subprocess.PIPE, text=True)
    assert process.stdout is not None
    return json.loads(process.stdout.readline())


def dispatch(case: str) -> None:
    directory = scope_directory()
    assert directory is not None
    if case == "success":
        child = blocked_child()
        atomic_json(directory / "children.json", [child])
        assert child["group"] == os.getpgrp()
        print("synthetic completed", flush=True)
    elif case in ("provisioning", "operation", "cleanup"):
        child = blocked_child()
        atomic_json(directory / "children.json", [child])
        stage = {
            "provisioning": "provisioning",
            "operation": "operation-batch",
            "cleanup": "resource-cleanup",
        }[case]
        if case == "cleanup":
            atomic_json(directory / "principal.json", {"succeeded": True})
            record_external_resource(
                kind="synthetic",
                identity="owned-disposable-namespace",
                remediation="synthetic resource record only",
            )
        set_stage(stage, resource="synthetic-resource", outstanding=["synthetic-caller"])
        print(f"blocked at {stage}", flush=True)
        Event().wait()
    elif case == "descendant":
        # Reproduce an exited worker with a living descendant: the original
        # WorkerPool.abort poll() condition would skip this worker entirely.
        script = """
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", sys.argv[1]], stdout=subprocess.PIPE, text=True)
print(child.stdout.readline().strip(), flush=True)
"""
        worker = subprocess.Popen(
            [sys.executable, "-c", script, CHILD], stdout=subprocess.PIPE, text=True
        )
        assert worker.stdout is not None
        child = json.loads(worker.stdout.readline())
        assert worker.wait(timeout=1) == 0
        assert child["pid"] in live_group_members(os.getpgrp(), time.monotonic() + 1)
        atomic_json(
            directory / "orphan.json",
            {
                "parent": worker.pid,
                "parent_returncode": worker.returncode,
                "descendant": child,
                "alive_after_parent_exit": True,
            },
        )
        print("original worker exited; descendant remains live", flush=True)
    elif case == "partial-startup":
        set_stage("worker-startup")
        children = [blocked_child(), blocked_child()]
        atomic_json(directory / "children.json", children)
        raise RuntimeError("synthetic third worker startup failure")
    elif case == "abnormal":
        child = blocked_child()
        atomic_json(directory / "children.json", [child])
        set_stage("operation-batch")
        os._exit(23)
    elif case == "assertion":
        set_stage("verification")
        raise AssertionError("synthetic assertion")
    elif case == "unexpected":
        raise ValueError("synthetic unexpected error")
    elif case == "pending":
        raise SyntheticPending("synthetic pending")
    elif case == "cleanup-error":
        atomic_json(directory / "principal.json", {"succeeded": True})
        set_stage("resource-cleanup", resource="synthetic-resource")
        raise RuntimeError("synthetic backend cleanup error")
    elif case == "stream-normal":
        command = json.loads(sys.stdin.readline())
        print(json.dumps({"echo": command}), flush=True)
    elif case == "stream":
        # Transport-transparent synthetic worker. Remain blocked after emitting
        # a ready frame, even if the central controller closes its input.
        child = blocked_child()
        atomic_json(directory / "children.json", [child])
        print('{"ready": true}', flush=True)
        Event().wait()
    else:
        raise ValueError("Unknown synthetic scenario")


if __name__ == "__main__":
    run_scenario(lambda: dispatch(sys.argv[1]), pending=(SyntheticPending,))
