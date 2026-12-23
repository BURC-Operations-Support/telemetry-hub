"""Existing worker orchestration self-tests executed inside owned scopes."""

import sys
import time
from pathlib import Path
from uuid import UUID

import pytest

from .concurrency_controller import BatchTimeout, WorkerPool, WorkerSpec
from .concurrency_model import Operation, Outcome, Verdict, check_history
from .concurrency_protocol import Watchdogs

A = UUID(int=1)


def test_worker_history_wire_roundtrip(tmp_path: Path) -> None:
    from .persistence_contract import StorageBinding, StorageTarget

    script = """
import json, os, sys, time
config = json.loads(sys.stdin.readline())
print(json.dumps({"ready": True, "pid": os.getpid()}), flush=True)
for line in sys.stdin:
    command = json.loads(line)
    if command["command"] == "prepare":
        operations = command["operations"]
        print(json.dumps({"armed": True}), flush=True)
    elif command["command"] == "go":
        # Exercise transport with a synthetic observation only, not storage.
        records = [{"operation": op, "outcome": {"receipt": None, "data": None, "error": "missing"},
                    "invoked": time.monotonic_ns(), "completed": time.monotonic_ns()} for op in operations]
        print(json.dumps({"records": records}), flush=True)
    elif command["command"] == "close":
        print(json.dumps({"closed": True}), flush=True)
        break
"""
    binding = StorageBinding(StorageTarget("synthetic", "ns"), "synthetic-identity", "ns")
    specs = [
        WorkerSpec(
            f"child-{i}",
            (sys.executable, "-c", script),
            {f"caller-{i}": binding},
            clock_domain=f"child-{i}",
        )
        for i in range(2)
    ]
    with WorkerPool(specs, tmp_path) as pool:
        assert len({item["pid"] for item in pool.identities}) == 2
        ops = [
            Operation(f"inspect-{i}", f"caller-{i}", "ns", "inspect", blob_id=A) for i in range(2)
        ]
        records = pool.batch(ops, pool.watchdogs.local)
        assert [record.operation for record in records] == ops
        assert all(record.outcome == Outcome(error="missing") for record in records)
        assert check_history(records).verdict is Verdict.VALID


def test_worker_prepare_shutdown_protocol(tmp_path: Path) -> None:
    script = """
import json, sys
json.loads(sys.stdin.readline()); print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    command=json.loads(line)["command"]
    if command=="prepare": print(json.dumps({"armed":True}), flush=True)
    elif command=="go": print(json.dumps({"records":[]}), flush=True)
    elif command=="close": print(json.dumps({"closed":True}), flush=True); break
"""
    specs = [WorkerSpec(f"child-{i}", (sys.executable, "-c", script), {}) for i in range(2)]
    with WorkerPool(specs, tmp_path) as pool:
        processes = list(pool.processes)
        assert pool.batch([], pool.watchdogs.local) == []
    assert all(process.returncode == 0 for process in processes)


def test_worker_timeout_kills_disposable_child(tmp_path: Path) -> None:
    script = """
import json, sys, threading
json.loads(sys.stdin.readline())
print(json.dumps({"ready": True}), flush=True)
sys.stdin.readline()
threading.Event().wait()
"""
    spec = WorkerSpec("blocked", (sys.executable, "-c", script), {})
    watchdogs = Watchdogs(local=0.2, cleanup=3)
    start = time.monotonic()
    with WorkerPool([spec], tmp_path, watchdogs) as pool:
        processes = list(pool.processes)
        with pytest.raises(BatchTimeout, match="outstanding workers"):
            pool.exchange([{"command": "block", "callers": ["blocked-caller"]}], watchdogs.local)
    assert processes[0].returncode is not None and processes[0].returncode < 0
    assert time.monotonic() - start < watchdogs.startup + watchdogs.cleanup
