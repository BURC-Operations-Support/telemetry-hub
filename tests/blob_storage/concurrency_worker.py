"""Independent interpreter worker; stdout is reserved for controller JSON frames."""

import io
import json
import os
import signal
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier
from typing import Any

from test_support.scope import within_scope

from telemetryhub.blob_storage import BlobConflictError, BlobNotFoundError, BlobStorageService

from .backend import create_persistence_adapter
from .concurrency_model import Operation, Outcome, metadata
from .concurrency_protocol import Watchdogs, decode_operation, encode_operation, encode_outcome
from .harness import RecordingLogger
from .persistence_harness import decode_binding
from .test_group_a import NonSeekableInput


def arm(seconds: float) -> None:
    # POSIX kernel watchdog also terminates a worker blocked in native code.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.setitimer(signal.ITIMER_REAL, seconds)


def receive() -> dict[str, Any]:
    line = sys.stdin.readline()
    if not line:
        raise RuntimeError("Controller disconnected")
    return json.loads(line)


def send(value: object) -> None:
    print(json.dumps(value), flush=True)


def execute(service: BlobStorageService, op: Operation) -> tuple[Outcome, int, int]:
    invoked = time.monotonic_ns()
    try:
        if op.kind == "store":
            assert op.data is not None and op.key is not None
            if op.probe:
                source = NonSeekableInput(op.data, max_chunk=257)
                receipt = service.store(source, idempotency_key=op.key)
                completed = time.monotonic_ns()
                assert source.read_sizes[-1] == 0
            else:
                with io.BytesIO(op.data) as source:
                    receipt = service.store(source, idempotency_key=op.key)
                    completed = time.monotonic_ns()
                    assert not source.closed and source.read() == b""
            outcome = Outcome(receipt=receipt)
        elif op.kind == "retrieve":
            assert op.blob_id is not None
            with io.BytesIO() as destination:
                service.retrieve(op.blob_id, destination)
                completed = time.monotonic_ns()
                assert not destination.closed
                outcome = Outcome(data=destination.getvalue())
        else:
            assert op.blob_id is not None
            receipt = service.inspect(op.blob_id)
            completed = time.monotonic_ns()
            outcome = Outcome(receipt=receipt)
    except BlobConflictError:
        completed = time.monotonic_ns()
        outcome = Outcome(error="conflict")
    except BlobNotFoundError:
        completed = time.monotonic_ns()
        outcome = Outcome(error="missing")
    return outcome, invoked, completed


def perform(service: BlobStorageService, op: Operation, barrier: Barrier) -> list[dict[str, Any]]:
    barrier.wait()
    outcome, invoked, completed = execute(service, op)
    records = [
        {
            "operation": encode_operation(op),
            "outcome": encode_outcome(outcome),
            "invoked": invoked,
            "completed": completed,
        }
    ]
    if op.probe and outcome.receipt is not None:
        assert op.data is not None
        receipt = outcome.receipt
        assert receipt == metadata(receipt.blob_id, op.data)
        # Probe immediately from this caller, while other concurrent calls can
        # still be outstanding. No synchronization is required inside storage.
        for kind in ("retrieve", "inspect"):
            probe = Operation(
                f"{op.identity}:{kind}", op.caller, op.namespace, kind, blob_id=receipt.blob_id
            )
            result, start, end = execute(service, probe)
            expected = Outcome(data=op.data) if kind == "retrieve" else Outcome(receipt=receipt)
            assert result == expected, f"Incomplete publication of {op.identity}"
            records.append(
                {
                    "operation": encode_operation(probe),
                    "outcome": encode_outcome(result),
                    "invoked": start,
                    "completed": end,
                }
            )
    return records


def main() -> None:
    if not within_scope():
        raise RuntimeError("Concurrency worker requires its host-local supervised scope")
    arm(Watchdogs().startup)
    config = receive()
    watchdogs = Watchdogs(**config["watchdogs"])
    arm(watchdogs.startup)
    adapter = create_persistence_adapter()
    with ExitStack() as stack:
        services: dict[str, BlobStorageService] = {}
        namespaces: dict[str, str] = {}
        shared = None
        for caller, raw in config["callers"].items():
            binding = decode_binding(raw)
            namespaces[caller] = binding.expected_namespace
            if config["shared"] and shared is not None:
                assert raw == next(iter(config["callers"].values()))
                services[caller] = shared
            else:
                service = stack.enter_context(adapter.reopen(binding, RecordingLogger()))
                services[caller] = service
                if config["shared"]:
                    shared = service
        send(
            {
                "ready": True,
                "pid": os.getpid(),
                "hostname": socket.gethostname(),
                "scope_supervised": True,
                "scope_group": os.getpgrp(),
            }
        )
        while True:
            arm(watchdogs.distributed)
            command = receive()
            if command["command"] == "close":
                arm(watchdogs.cleanup)
                break
            assert command["command"] == "prepare"
            arm(watchdogs.distributed)
            ops = [decode_operation(value) for value in command["operations"]]
            assert len({op.caller for op in ops}) == len(ops)
            assert all(namespaces[op.caller] == op.namespace for op in ops)
            send({"armed": True})
            assert receive()["command"] == "go"
            arm(command["timeout"])
            records: list[dict[str, Any]] = []
            if ops:
                barrier = Barrier(len(ops), timeout=watchdogs.barrier)
                with ThreadPoolExecutor(max_workers=len(ops)) as pool:
                    futures = [pool.submit(perform, services[op.caller], op, barrier) for op in ops]
                    for future in futures:
                        records.extend(future.result())
            send({"records": records})
    send({"closed": True})
    signal.setitimer(signal.ITIMER_REAL, 0)


if __name__ == "__main__":
    main()
